#!/bin/bash
# 每周一到周五17点定时执行股票分析脚本
# 第一批任务：数据更新（按顺序执行）
# 第二批任务：选股分析（待第一批全部完成后按顺序执行）
# 第三批任务：选股结果回测回填
# 第四批任务：报告生成
# 第五批任务：数据与任务监控
# 任一任务失败后默认等待1分钟自动重试，最多重试3次；仍失败则停止任务并退出

set -e

# 跨平台：脚本所在目录自推导（不再硬编码开发者机器的绝对路径）
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# 跨平台虚拟环境解释器：Windows venv 为 .venv/Scripts/python.exe，类 Unix 为 .venv/bin/python3
if [[ -x "${SCRIPT_DIR}/.venv/Scripts/python.exe" ]]; then
    VENV_PYTHON="${SCRIPT_DIR}/.venv/Scripts/python.exe"
else
    VENV_PYTHON="${SCRIPT_DIR}/.venv/bin/python3"
fi
LOG_DIR="${SCRIPT_DIR}/cron_logs"
DATE=$(date +%Y%m%d_%H%M%S)
# 失败重试间隔：默认60秒（1分钟），可通过环境变量覆盖
RETRY_INTERVAL_SECONDS="${RETRY_INTERVAL_SECONDS:-60}"
# 单个任务最多失败重试次数：默认3次，可通过环境变量覆盖
MAX_RETRY_TIMES="${MAX_RETRY_TIMES:-3}"

# 跨平台：强制所有 Python 子进程以 UTF-8 输出。
# Windows 默认 stdout 编码为 GBK，各脚本日志里的中文/emoji（✅❌📊 等）会触发
# UnicodeEncodeError 直接中断任务；写日志文件也与 app.py 的 utf-8 回读保持一致。
export PYTHONIOENCODING=utf-8
export PYTHONUTF8=1

mkdir -p "${LOG_DIR}"

# ---- 运行状态标记（供 pages/任务与数据监控.html 判断“运行中”是否真实） ----
LOCK_DIR="${LOG_DIR}/.run.lock"          # 单实例锁目录（mkdir 原子性）
RUN_PID_FILE="${LOG_DIR}/daily_stock.pid"        # 首行 pid、次行 run_id
HEARTBEAT_FILE="${LOG_DIR}/daily_stock.heartbeat" # 每 30 秒刷新 mtime
FINISHED_FILE="${LOG_DIR}/daily_stock.finished"   # 正常/异常退出时写入本轮 run_id
HEARTBEAT_PID=""

file_mtime_epoch() {
    # 跨平台取文件修改时间（BSD/macOS 为 date -r，GNU 为 date -r / stat -c）
    date -r "$1" +%s 2>/dev/null || stat -c %Y "$1" 2>/dev/null || echo 0
}

# 单实例锁：避免定时调度与页面“一键执行”并发跑两轮——互相删除日志、抢同一批数据库行
acquire_run_lock() {
    if mkdir "${LOCK_DIR}" 2>/dev/null; then
        return 0
    fi
    # 锁目录已存在：心跳仍在 2 分钟内更新说明上一轮确实还在跑，本轮直接跳过
    if [ -f "${HEARTBEAT_FILE}" ]; then
        local hb now
        hb=$(file_mtime_epoch "${HEARTBEAT_FILE}")
        now=$(date +%s)
        if [ $((now - hb)) -lt 120 ]; then
            return 1
        fi
    fi
    rm -rf "${LOCK_DIR}"            # 上一轮已中断，清掉陈旧锁后重试一次
    mkdir "${LOCK_DIR}" 2>/dev/null
}

cleanup_run_state() {
    if [ -n "${HEARTBEAT_PID}" ]; then
        kill "${HEARTBEAT_PID}" 2>/dev/null
    fi
    printf '%s\n' "${DATE}" > "${FINISHED_FILE}" 2>/dev/null
    rm -f "${RUN_PID_FILE}" "${HEARTBEAT_FILE}" 2>/dev/null
    rmdir "${LOCK_DIR}" 2>/dev/null
    return 0
}

if ! acquire_run_lock; then
    skip_msg="[$(date '+%Y-%m-%d %H:%M:%S')] 上一轮任务仍在运行（心跳未过期），本次跳过执行"
    echo "${skip_msg}" >> "${LOG_DIR}/daily_stock_skipped_$(date +%Y%m%d).log"
    echo "${skip_msg}"          # 同时写到 stdout，供「一键执行」日志与状态展示
    exit 3                      # 退出码 3 = 跳过（区别于 0 成功 / 1 失败），避免被显示为“成功”
fi
trap cleanup_run_state EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

printf '%s\n%s\n' "$$" "${DATE}" > "${RUN_PID_FILE}"
touch "${HEARTBEAT_FILE}"

# 心跳：每 30 秒刷新一次；主进程消失后循环自动结束，页面不会再永久显示“运行中”
(
    while kill -0 "$$" 2>/dev/null; do
        touch "${HEARTBEAT_FILE}"
        sleep 30
    done
) &
HEARTBEAT_PID=$!

# 只清理 7 天前的历史日志（不再 rm -rf 整个目录，避免误删其它正在写入的日志）
find "${LOG_DIR}" -maxdepth 1 -type f -name '*.log' -mtime +7 -delete 2>/dev/null || true

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $1" | tee -a "${LOG_DIR}/daily_stock_${DATE}.log"
}

# 串行任务失败重试：最多重试 MAX_RETRY_TIMES 次，成功后返回0并进入下一步骤；
# 超过最大重试次数返回1，由调用侧记录失败并停止后续任务
run_with_retry() {
    local retry_no=0
    local task_name="${2:-${1:-未知任务}}"
    until "$@"; do
        if [ "${retry_no}" -ge "${MAX_RETRY_TIMES}" ]; then
            log "任务 ${task_name} 已重试 ${retry_no} 次仍失败，达到最大重试次数 ${MAX_RETRY_TIMES}，放弃执行"
            return 1
        fi
        retry_no=$((retry_no + 1))
        log "任务 ${task_name} 执行失败，${RETRY_INTERVAL_SECONDS} 秒后进行第 ${retry_no}/${MAX_RETRY_TIMES} 次自动重试"
        sleep "${RETRY_INTERVAL_SECONDS}"
    done
}

log "=========================================="
log "开始执行每日股票分析任务"
log "=========================================="

cd "${SCRIPT_DIR}"

log "========== 第一批任务：数据更新 =========="


# 步骤1：指数日交易数据
log "[步骤1/36] 开始执行 指数日交易数据 (update_stock_index_daily.py)..."
if run_with_retry ${VENV_PYTHON} update_stock_index_daily.py >> "${LOG_DIR}/update_stock_index_daily_${DATE}.log" 2>&1; then
    log "[步骤1/36] ✅ 指数日交易数据 (update_stock_index_daily.py) 执行成功"
else
    log "[步骤1/36] ❌ 指数日交易数据 (update_stock_index_daily.py) 执行失败，停止任务"
    exit 1
fi

# 步骤2：股指期货日交易数据
log "[步骤2/36] 开始执行 股指期货日交易数据 (update_stock_index_future_daily.py)..."
if run_with_retry ${VENV_PYTHON} update_stock_index_future_daily.py >> "${LOG_DIR}/update_stock_index_future_daily_${DATE}.log" 2>&1; then
    log "[步骤2/36] ✅ 股指期货日交易数据 (update_stock_index_future_daily.py) 执行成功"
else
    log "[步骤2/36] ❌ 股指期货日交易数据 (update_stock_index_future_daily.py) 执行失败，停止任务"
    exit 1
fi

# 步骤3：融资融券数据
log "[步骤3/36] 开始执行 融资融券数据 (update_rzrq_ye_daily.py)..."
if run_with_retry ${VENV_PYTHON} update_rzrq_ye_daily.py >> "${LOG_DIR}/update_rzrq_ye_daily_${DATE}.log" 2>&1; then
    log "[步骤3/36] ✅ 融资融券数据 (update_rzrq_ye_daily.py) 执行成功"
else
    log "[步骤3/36] ❌ 融资融券数据 (update_rzrq_ye_daily.py) 执行失败，停止任务"
    exit 1
fi

# 步骤4：个股交易数据
log "[步骤4/36] 开始执行 个股交易数据 (update_stock_daily.py)..."
if run_with_retry ${VENV_PYTHON} update_stock_daily.py >> "${LOG_DIR}/update_stock_daily_${DATE}.log" 2>&1; then
    log "[步骤4/36] ✅ 个股交易数据 (update_stock_daily.py) 执行成功"
else
    log "[步骤4/36] ❌ 个股交易数据 (update_stock_daily.py) 执行失败，停止任务"
    exit 1
fi

# 步骤5：股票基础信息
log "[步骤5/36] 开始执行 股票基础信息 (update_stock_info_daily.py)..."
if run_with_retry ${VENV_PYTHON} update_stock_info_daily.py >> "${LOG_DIR}/update_stock_info_daily_${DATE}.log" 2>&1; then
    log "[步骤5/36] ✅ 股票基础信息 (update_stock_info_daily.py) 执行成功"
else
    log "[步骤5/36] ❌ 股票基础信息 (update_stock_info_daily.py) 执行失败，停止任务"
    exit 1
fi

# 步骤6：股票日基本交易指标数据
log "[步骤6/36] 开始执行 股票日基本交易指标数据 (update_stock_daily_basic_info_daily.py)..."
if run_with_retry ${VENV_PYTHON} update_stock_daily_basic_info_daily.py >> "${LOG_DIR}/update_stock_daily_basic_info_daily_${DATE}.log" 2>&1; then
    log "[步骤6/36] ✅ 股票日基本交易指标数据 (update_stock_daily_basic_info_daily.py) 执行成功"
else
    log "[步骤6/36] ❌ 股票日基本交易指标数据 (update_stock_daily_basic_info_daily.py) 执行失败，停止任务"
    exit 1
fi

# 步骤7：个股MA5/MA30打标
log "[步骤7/36] 开始执行 个股MA5/MA30打标 (update_stock_daily_ma5_ma30.py)..."
if run_with_retry ${VENV_PYTHON} update_stock_daily_ma5_ma30.py >> "${LOG_DIR}/update_stock_daily_ma5_ma30_${DATE}.log" 2>&1; then
    log "[步骤7/36] ✅ 个股MA5/MA30打标 (update_stock_daily_ma5_ma30.py) 执行成功"
else
    log "[步骤7/36] ❌ 个股MA5/MA30打标 (update_stock_daily_ma5_ma30.py) 执行失败，停止任务"
    exit 1
fi

# 步骤8：个股布林轨BOLL（基于 stock_daily_t 自算：前复权 + 20根窗口 + 断档过滤 + 增量更新）
# 依赖步骤4已写入 qfq_adj_factor；除权除息后脚本自动识别并全量重算该股历史
log "[步骤8/36] 开始执行 个股布林轨BOLL (update_stock_daily_boll.py)..."
if run_with_retry ${VENV_PYTHON} update_stock_daily_boll.py >> "${LOG_DIR}/update_stock_daily_boll_${DATE}.log" 2>&1; then
    log "[步骤8/36] ✅ 个股布林轨BOLL (update_stock_daily_boll.py) 执行成功"
else
    log "[步骤8/36] ❌ 个股布林轨BOLL (update_stock_daily_boll.py) 执行失败，停止任务"
    exit 1
fi

# 步骤9：个股turning_point打标
log "[步骤9/36] 开始执行 个股turning_point打标 (update_stock_daily_turning_point.py)..."
if run_with_retry ${VENV_PYTHON} update_stock_daily_turning_point.py >> "${LOG_DIR}/update_stock_daily_turning_point_${DATE}.log" 2>&1; then
    log "[步骤9/36] ✅ 个股turning_point打标 (update_stock_daily_turning_point.py) 执行成功"
else
    log "[步骤9/36] ❌ 个股turning_point打标 (update_stock_daily_turning_point.py) 执行失败，停止任务"
    exit 1
fi

# 步骤10：股票技术面指标数据
log "[步骤10/36] 开始执行 股票技术面指标数据 (update_stock_daily_factor.py)..."
if run_with_retry ${VENV_PYTHON} update_stock_daily_factor.py >> "${LOG_DIR}/update_stock_daily_factor_${DATE}.log" 2>&1; then
    log "[步骤10/36] ✅ 股票技术面指标数据 (update_stock_daily_factor.py) 执行成功"
else
    log "[步骤10/36] ❌ 股票技术面指标数据 (update_stock_daily_factor.py) 执行失败，停止任务"
    exit 1
fi

# 步骤11：全市场短线强弱得分回填
log "[步骤11/36] 开始执行 全市场短线强弱得分回填 (update_stock_daily_short_strength.py)..."
if run_with_retry ${VENV_PYTHON} update_stock_daily_short_strength.py >> "${LOG_DIR}/update_stock_daily_short_strength_${DATE}.log" 2>&1; then
    log "[步骤11/36] ✅ 全市场短线强弱得分回填 (update_stock_daily_short_strength.py) 执行成功"
else
    log "[步骤11/36] ❌ 全市场短线强弱得分回填 (update_stock_daily_short_strength.py) 执行失败，停止任务"
    exit 1
fi

# 步骤12：沪深交易所市场总貌数据
log "[步骤12/36] 开始执行 沪深交易所市场总貌数据 (update_exchange_market_overview.py)..."
if run_with_retry ${VENV_PYTHON} update_exchange_market_overview.py >> "${LOG_DIR}/update_exchange_market_overview_${DATE}.log" 2>&1; then
    log "[步骤12/36] ✅ 沪深交易所市场总貌数据 (update_exchange_market_overview.py) 执行成功"
else
    log "[步骤12/36] ❌ 沪深交易所市场总貌数据 (update_exchange_market_overview.py) 执行失败，停止任务"
    exit 1
fi

# 步骤13：核心指数日K线（上证指数/科创50/创业板指/中证全指）
# 注意：必须先于步骤14执行——回测指标回填依赖 index_daily_t 当日指数收盘计算 T+10 同期指数涨幅
log "[步骤13/36] 开始执行 核心指数日K线 (update_market_index_daily.py)..."
if run_with_retry ${VENV_PYTHON} update_market_index_daily.py >> "${LOG_DIR}/update_market_index_daily_${DATE}.log" 2>&1; then
    log "[步骤13/36] ✅ 核心指数日K线 (update_market_index_daily.py) 执行成功"
else
    log "[步骤13/36] ❌ 核心指数日K线 (update_market_index_daily.py) 执行失败，停止任务"
    exit 1
fi

# 步骤14：ETF日线行情数据
# 批量模式：按交易日1次接口调用，15点前自动取上一交易日
log "[步骤14/36] 开始执行 ETF日线行情数据 (update_etf_daily.py)..."
if run_with_retry ${VENV_PYTHON} update_etf_daily.py >> "${LOG_DIR}/update_etf_daily_${DATE}.log" 2>&1; then
    log "[步骤14/36] ✅ ETF日线行情数据 (update_etf_daily.py) 执行成功"
else
    log "[步骤14/36] ❌ ETF日线行情数据 (update_etf_daily.py) 执行失败，停止任务"
    exit 1
fi

# 步骤15：中金所股指期货多空持仓（官网盘后约16:15发布，前20名会员官方口径）
log "[步骤15/36] 开始执行 中金所股指期货多空持仓 (update_cffex_position.py)..."
if run_with_retry ${VENV_PYTHON} update_cffex_position.py >> "${LOG_DIR}/update_cffex_position_${DATE}.log" 2>&1; then
    log "[步骤15/36] ✅ 中金所股指期货多空持仓 (update_cffex_position.py) 执行成功"
else
    log "[步骤15/36] ❌ 中金所股指期货多空持仓 (update_cffex_position.py) 执行失败，停止任务"
    exit 1
fi

# 步骤16：选股结果 T+10 回测指标回填（依赖步骤4个股日线与步骤12指数日K线均已完成）
log "[步骤16/36] 开始执行 选股结果回测指标回填 (update_strategy_selected_stock_daily.py)..."
if run_with_retry ${VENV_PYTHON} update_strategy_selected_stock_daily.py >> "${LOG_DIR}/update_strategy_selected_stock_daily_${DATE}.log" 2>&1; then
    log "[步骤16/36] ✅ 选股结果回测指标回填 (update_strategy_selected_stock_daily.py) 执行成功"
else
    log "[步骤16/36] ❌ 选股结果回测指标回填 (update_strategy_selected_stock_daily.py) 执行失败，停止任务"
    exit 1
fi

# 步骤17：十大股东/十大流通股东数据更新
log "[步骤17/36] 开始执行 十大股东/十大流通股东数据 (update_stock_sharehold_top10.py)..."
if run_with_retry ${VENV_PYTHON} update_stock_sharehold_top10.py >> "${LOG_DIR}/update_stock_sharehold_top10_${DATE}.log" 2>&1; then
    log "[步骤17/36] ✅ 十大股东/十大流通股东数据 (update_stock_sharehold_top10.py) 执行成功"
else
    log "[步骤17/36] ❌ 十大股东/十大流通股东数据 (update_stock_sharehold_top10.py) 执行失败，停止任务"
    exit 1
fi

# 步骤18：核心宽基指数成分股涨跌统计（写入 index_breadth_daily_t）
log "[步骤18/36] 开始执行 指数成分股涨跌统计 (update_index_breadth.py)..."
if run_with_retry ${VENV_PYTHON} update_index_breadth.py >> "${LOG_DIR}/update_index_breadth_${DATE}.log" 2>&1; then
    log "[步骤18/36] ✅ 指数成分股涨跌统计 (update_index_breadth.py) 执行成功"
else
    log "[步骤18/36] ❌ 指数成分股涨跌统计 (update_index_breadth.py) 执行失败，停止任务"
    exit 1
fi

# 步骤19：股东人数
log "[步骤19/36] 开始执行 股东人数 (update_stock_sharehold_num.py)..."
if run_with_retry ${VENV_PYTHON} update_stock_sharehold_num.py >> "${LOG_DIR}/update_stock_sharehold_num_${DATE}.log" 2>&1; then
    log "[步骤19/36] ✅ 股东人数 (update_stock_sharehold_num.py) 执行成功"
else
    log "[步骤19/36] ❌ 股东人数 (update_stock_sharehold_num.py) 执行失败，停止任务"
    exit 1
fi

# 步骤20：公募基金持仓数据（仅 4/8/10 月末同步，其余日期跳过）
# 公募基金在 4月30日（一季报）、8月31日（半年报）、10月31日（三季报）披露后才会有新数据
# --periods 2 同时回补上一季度：4/30 那次会补上年报（1231），否则年报持仓永远不会被自动同步
log "[步骤20/36] 开始执行 公募基金持仓数据 (update_public_fund_stock.py)..."
if [ "$(date +%m%d)" = "0430" ] || [ "$(date +%m%d)" = "0831" ] || [ "$(date +%m%d)" = "1031" ]; then
    if run_with_retry ${VENV_PYTHON} update_public_fund_stock.py --periods 2 >> "${LOG_DIR}/update_public_fund_stock_${DATE}.log" 2>&1; then
        log "[步骤20/36] ✅ 公募基金持仓数据 (update_public_fund_stock.py) 执行成功"
    else
        log "[步骤20/36] ❌ 公募基金持仓数据 (update_public_fund_stock.py) 执行失败，停止任务"
        exit 1
    fi
else
    log "[步骤20/36] ✅ 公募基金持仓数据 (update_public_fund_stock.py) 执行成功（非4/8/10月末，跳过同步）"
fi

# 步骤21：公募基金份额数据（仅 4/8/10 月末同步，其余日期跳过）
log "[步骤21/36] 开始执行 公募基金份额数据 (update_public_fund_share.py)..."
if [ "$(date +%m%d)" = "0430" ] || [ "$(date +%m%d)" = "0831" ] || [ "$(date +%m%d)" = "1031" ]; then
    if run_with_retry ${VENV_PYTHON} update_public_fund_share.py >> "${LOG_DIR}/update_public_fund_share_${DATE}.log" 2>&1; then
        log "[步骤21/36] ✅ 公募基金份额数据 (update_public_fund_share.py) 执行成功"
    else
        log "[步骤21/36] ❌ 公募基金份额数据 (update_public_fund_share.py) 执行失败，停止任务"
        exit 1
    fi
else
    log "[步骤21/36] ✅ 公募基金份额数据 (update_public_fund_share.py) 执行成功（非4/8/10月末，跳过同步）"
fi

# 步骤22：训练数据月度拉取（每月 1 日与 13 日各执行一次，拉取上一个自然月的全部交易日）
# pull_stock_basic_history_data_as_csv.py / pull_stock_history_data_as_csv.py / pull_index_history_data_as_csv.py 按月输出
# CSV 到 stock_history_data/ 目录供历史回测使用；--overwrite 保证上月文件完整重生成。
# 13 日那次用于补拉/修正 1 日拉取时可能尚未完整落库的上月数据。
log "[步骤22/36] 开始执行 训练数据月度拉取 (pull_*_history_data_as_csv.py)..."
if [ "$(date +%d)" = "01" ] || [ "$(date +%d)" = "13" ]; then
    # 上一个自然月的起止日期：用 Python 计算，避免 BSD/GNU date 的参数差异
    PREV_RANGE=$(${VENV_PYTHON} -c "import datetime as d; f=d.date.today().replace(day=1); e=f-d.timedelta(days=1); print(e.replace(day=1).strftime('%Y%m%d'), e.strftime('%Y%m%d'))")
    PREV_START=${PREV_RANGE%% *}
    PREV_END=${PREV_RANGE##* }
    log "[步骤22/36] 训练数据区间：${PREV_START} ~ ${PREV_END}"
    for TRAIN_SCRIPT in pull_stock_basic_history_data_as_csv.py pull_stock_history_data_as_csv.py pull_index_history_data_as_csv.py; do
        log "[步骤22/36] 开始执行 ${TRAIN_SCRIPT}（${PREV_START}~${PREV_END}）..."
        if run_with_retry ${VENV_PYTHON} "${TRAIN_SCRIPT}" --start "${PREV_START}" --end "${PREV_END}" --overwrite >> "${LOG_DIR}/${TRAIN_SCRIPT%.py}_${DATE}.log" 2>&1; then
            log "[步骤22/36] ✅ ${TRAIN_SCRIPT} 执行成功"
        else
            log "[步骤22/36] ❌ ${TRAIN_SCRIPT} 执行失败，停止任务"
            exit 1
        fi
    done
else
    log "[步骤22/36] ✅ 训练数据月度拉取 执行成功（非每月1日/13日，跳过）"
fi

log "========== 第二批任务：选股策略 =========="

# 步骤23：近120日区间突破策略
log "[步骤23/36] 开始执行 近120日区间突破策略 (select_newhigh_in_120d.py)..."
if run_with_retry ${VENV_PYTHON} select_newhigh_in_120d.py >> "${LOG_DIR}/select_newhigh_in_120d_${DATE}.log" 2>&1; then
    log "[步骤23/36] ✅ 近120日区间突破策略 (select_newhigh_in_120d.py) 执行成功"
else
    log "[步骤23/36] ❌ 近120日区间突破策略 (select_newhigh_in_120d.py) 执行失败，停止任务"
    exit 1
fi

# 步骤24：当日涨停股票策略
log "[步骤24/36] 开始执行 当日涨停股票策略 (select_limitup_1d.py)..."
if run_with_retry ${VENV_PYTHON} select_limitup_1d.py >> "${LOG_DIR}/select_limitup_1d_${DATE}.log" 2>&1; then
    log "[步骤24/36] ✅ 当日涨停股票策略 (select_limitup_1d.py) 执行成功"
else
    log "[步骤24/36] ❌ 当日涨停股票策略 (select_limitup_1d.py) 执行失败，停止任务"
    exit 1
fi

# 步骤25：二浪日线选股策略
log "[步骤25/36] 开始执行 二浪日线选股策略 (select_2wave_daily.py)..."
if run_with_retry ${VENV_PYTHON} select_2wave_daily.py >> "${LOG_DIR}/select_2wave_daily_${DATE}.log" 2>&1; then
    log "[步骤25/36] ✅ 二浪日线选股策略 (select_2wave_daily.py) 执行成功"
else
    log "[步骤25/36] ❌ 二浪日线选股策略 (select_2wave_daily.py) 执行失败，停止任务"
    exit 1
fi

# 步骤26：底部反弹选股策略
log "[步骤26/36] 开始执行 底部反弹选股策略 (select_bottom_bounce.py)..."
if run_with_retry ${VENV_PYTHON} select_bottom_bounce.py >> "${LOG_DIR}/select_bottom_bounce_${DATE}.log" 2>&1; then
    log "[步骤26/36] ✅ 底部反弹选股策略 (select_bottom_bounce.py) 执行成功"
else
    log "[步骤26/36] ❌ 底部反弹选股策略 (select_bottom_bounce.py) 执行失败，停止任务"
    exit 1
fi

# 步骤27：40日ma30走平选股（近40日两段MA30斜率均在0~0.1 + 近3日至少一日涨幅>5%）
log "[步骤27/36] 开始执行 40日ma30走平选股 (select_ma30_smooth_40d.py)..."
if run_with_retry ${VENV_PYTHON} select_ma30_smooth_40d.py >> "${LOG_DIR}/select_ma30_smooth_40d_${DATE}.log" 2>&1; then
    log "[步骤27/36] ✅ 40日ma30走平选股 (select_ma30_smooth_40d.py) 执行成功"   
else
    log "[步骤27/36] ❌ 40日ma30走平选股 (select_ma30_smooth_40d.py) 执行失败，停止任务"
    exit 1
fi

# 步骤28：V型反转选股（缩量下跌触底 → 放量上涨 → 缩量回调）
log "[步骤28/36] 开始执行 V型反转选股策略 (select_v_reverse.py)..."
if run_with_retry ${VENV_PYTHON} select_v_reverse.py >> "${LOG_DIR}/select_v_reverse_${DATE}.log" 2>&1; then
    log "[步骤28/36] ✅ V型反转选股策略 (select_v_reverse.py) 执行成功"
else
    log "[步骤28/36] ❌ V型反转选股策略 (select_v_reverse.py) 执行失败，停止任务"
    exit 1
fi

log "========== 第三批任务：选股结果回测回填 =========="

# 步骤29：选股结果回测回填
log "[步骤29/36] 开始执行 选股结果回测回填 (backtest_strategy_results.py)..."
if run_with_retry ${VENV_PYTHON} backtest_strategy_results.py >> "${LOG_DIR}/backtest_strategy_results_${DATE}.log" 2>&1; then
    log "[步骤29/36] ✅ 选股结果回测回填 (backtest_strategy_results.py) 执行成功"
else
    log "[步骤29/36] ❌ 选股结果回测回填 (backtest_strategy_results.py) 执行失败，停止任务"
    exit 1
fi

# 步骤30：策略结果分析统计
log "[步骤30/36] 开始执行 策略结果分析统计 (calc_strategy_selected_stock_daily.py)..."
if run_with_retry ${VENV_PYTHON} calc_strategy_selected_stock_daily.py >> "${LOG_DIR}/calc_strategy_selected_stock_daily_${DATE}.log" 2>&1; then
    log "[步骤30/36] ✅ 策略结果分析统计 (calc_strategy_selected_stock_daily.py) 执行成功"
else
    log "[步骤30/36] ❌ 策略结果分析统计 (calc_strategy_selected_stock_daily.py) 执行失败，停止任务"
    exit 1
fi

log "========== 第四批任务：报告生成 =========="

# 步骤31：大盘指标体系
log "[步骤31/36] 开始执行 大盘指标体系 (report_market_overview_metrix.py)..."
if run_with_retry ${VENV_PYTHON} report_market_overview_metrix.py >> "${LOG_DIR}/report_market_overview_metrix_${DATE}.log" 2>&1; then
    log "[步骤31/36] ✅ 大盘指标体系 (report_market_overview_metrix.py) 执行成功"
else
    log "[步骤31/36] ❌ 大盘指标体系 (report_market_overview_metrix.py) 执行失败，停止任务"
    exit 1
fi

# 步骤32：行业短线热度分析
log "[步骤32/36] 开始执行 行业短线热度分析 (calc_industry_heat_daily.py)..."
if run_with_retry ${VENV_PYTHON} calc_industry_heat_daily.py >> "${LOG_DIR}/calc_industry_heat_daily_${DATE}.log" 2>&1; then
    log "[步骤32/36] ✅ 行业短线热度分析 (calc_industry_heat_daily.py) 执行成功"
else
    log "[步骤32/36] ❌ 行业短线热度分析 (calc_industry_heat_daily.py) 执行失败，停止任务"
    exit 1
fi

log "========== 第五批任务：任务与数据监控 =========="

# 步骤33：股票监控预警扫描（读取监控规则，按最新交易日行情判断是否触发并写预警日志）
log "[步骤33/36] 开始执行 股票监控预警扫描 (monitor_stock_trigger_rule.py)..."
if run_with_retry ${VENV_PYTHON} monitor_stock_trigger_rule.py >> "${LOG_DIR}/monitor_stock_trigger_rule_${DATE}.log" 2>&1; then
    log "[步骤33/36] ✅ 股票监控预警扫描 (monitor_stock_trigger_rule.py) 执行成功"
else
    log "[步骤33/36] ❌ 股票监控预警扫描 (monitor_stock_trigger_rule.py) 执行失败，停止任务"
    exit 1
fi

# 步骤34：数据更新监控
log "[步骤34/36] 开始执行 数据更新监控 (monitor_data_update_complete.py)..."
if run_with_retry ${VENV_PYTHON} monitor_data_update_complete.py >> "${LOG_DIR}/monitor_data_update_complete_${DATE}.log" 2>&1; then
    log "[步骤34/36] ✅ 数据更新监控 (monitor_data_update_complete.py) 执行成功"
else
    log "[步骤34/36] ❌ 数据更新监控 (monitor_data_update_complete.py) 执行失败，停止任务"
    exit 1
fi

# 步骤35：任务运行监控
log "[步骤35/36] 开始执行 任务运行监控 (monitor_run_daily_tasks_complete.py)..."
if run_with_retry ${VENV_PYTHON} monitor_run_daily_tasks_complete.py >> "${LOG_DIR}/monitor_run_daily_tasks_complete_${DATE}.log" 2>&1; then
    log "[步骤35/36] ✅ 任务运行监控 (monitor_run_daily_tasks_complete.py) 执行成功"
else
    log "[步骤35/36] ❌ 任务运行监控 (monitor_run_daily_tasks_complete.py) 执行失败，停止任务"
    exit 1
fi

log "========== 第六批任务：删除历史分析报告 =========="


# 步骤36：删除历史分析报告
log "[步骤36/36] 开始执行 删除历史分析报告 (delete_stock_analysis_report_before_3d.py)..."
if run_with_retry ${VENV_PYTHON} delete_stock_analysis_report_before_3d.py >> "${LOG_DIR}/delete_stock_analysis_report_before_3d_${DATE}.log" 2>&1; then
    log "[步骤36/36] ✅ 删除历史分析报告 (delete_stock_analysis_report_before_3d.py) 执行成功"
else
    log "[步骤36/36] ❌ 删除历史分析报告 (delete_stock_analysis_report_before_3d.py) 执行失败，停止任务"
    exit 1
fi


log "=========================================="
log "🎉 所有任务执行完成！"
log "=========================================="

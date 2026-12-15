#!/bin/bash
# 每周一到周五17点定时执行股票分析脚本
# 第一批任务：数据更新（按顺序执行）
# 第二批任务：选股分析（待第一批全部完成后按顺序执行）
# 第三批任务：选股结果回测回填
# 第四批任务：报告生成
# 第五批任务：数据与任务监控
# 任一任务失败后默认等待5分钟自动重试，成功后继续执行后续任务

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
# 失败重试间隔：默认300秒（5分钟），可通过环境变量覆盖
RETRY_INTERVAL_SECONDS="${RETRY_INTERVAL_SECONDS:-300}"

# 跨平台：强制所有 Python 子进程以 UTF-8 输出。
# Windows 默认 stdout 编码为 GBK，各脚本日志里的中文/emoji（✅❌📊 等）会触发
# UnicodeEncodeError 直接中断任务；写日志文件也与 app.py 的 utf-8 回读保持一致。
export PYTHONIOENCODING=utf-8
export PYTHONUTF8=1

rm -rf "${LOG_DIR}"
mkdir -p "${LOG_DIR}"

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $1" | tee -a "${LOG_DIR}/daily_stock_${DATE}.log"
}

# 串行任务失败重试：保持后续任务不提前执行，成功后返回0并进入下一步骤
run_with_retry() {
    local retry_no=0
    local task_name="${2:-${1:-未知任务}}"
    until "$@"; do
        retry_no=$((retry_no + 1))
        log "任务 ${task_name} 执行失败，${RETRY_INTERVAL_SECONDS} 秒后进行第 ${retry_no} 次自动重试"
        sleep "${RETRY_INTERVAL_SECONDS}"
    done
}

log "=========================================="
log "开始执行每日股票分析任务"
log "=========================================="

cd "${SCRIPT_DIR}"

log "========== 第一批任务：数据更新 =========="


# 步骤1：指数日交易数据
log "[步骤1/34] 开始执行 指数日交易数据 (update_stock_index_daily.py)..."
if run_with_retry ${VENV_PYTHON} update_stock_index_daily.py >> "${LOG_DIR}/update_stock_index_daily_${DATE}.log" 2>&1; then
    log "[步骤1/34] ✅ 指数日交易数据 (update_stock_index_daily.py) 执行成功"
else
    log "[步骤1/34] ❌ 指数日交易数据 (update_stock_index_daily.py) 执行失败，停止任务"
    exit 1
fi

# 步骤2：股指期货日交易数据
log "[步骤2/34] 开始执行 股指期货日交易数据 (update_stock_index_future_daily.py)..."
if run_with_retry ${VENV_PYTHON} update_stock_index_future_daily.py >> "${LOG_DIR}/update_stock_index_future_daily_${DATE}.log" 2>&1; then
    log "[步骤2/34] ✅ 股指期货日交易数据 (update_stock_index_future_daily.py) 执行成功"
else
    log "[步骤2/34] ❌ 股指期货日交易数据 (update_stock_index_future_daily.py) 执行失败，停止任务"
    exit 1
fi

# 步骤3：融资融券数据
log "[步骤3/34] 开始执行 融资融券数据 (update_rzrq_ye_daily.py)..."
if run_with_retry ${VENV_PYTHON} update_rzrq_ye_daily.py >> "${LOG_DIR}/update_rzrq_ye_daily_${DATE}.log" 2>&1; then
    log "[步骤3/34] ✅ 融资融券数据 (update_rzrq_ye_daily.py) 执行成功"
else
    log "[步骤3/34] ❌ 融资融券数据 (update_rzrq_ye_daily.py) 执行失败，停止任务"
    exit 1
fi

# 步骤4：个股交易数据
log "[步骤4/34] 开始执行 个股交易数据 (update_stock_daily.py)..."
if run_with_retry ${VENV_PYTHON} update_stock_daily.py >> "${LOG_DIR}/update_stock_daily_${DATE}.log" 2>&1; then
    log "[步骤4/34] ✅ 个股交易数据 (update_stock_daily.py) 执行成功"
else
    log "[步骤4/34] ❌ 个股交易数据 (update_stock_daily.py) 执行失败，停止任务"
    exit 1
fi

# 步骤5：股票基础信息
log "[步骤5/34] 开始执行 股票基础信息 (update_stock_info_daily.py)..."
if run_with_retry ${VENV_PYTHON} update_stock_info_daily.py >> "${LOG_DIR}/update_stock_info_daily_${DATE}.log" 2>&1; then
    log "[步骤5/34] ✅ 股票基础信息 (update_stock_info_daily.py) 执行成功"
else
    log "[步骤5/34] ❌ 股票基础信息 (update_stock_info_daily.py) 执行失败，停止任务"
    exit 1
fi

# 步骤6：股票日基本交易指标数据
log "[步骤6/34] 开始执行 股票日基本交易指标数据 (update_stock_daily_basic_info_daily.py)..."
if run_with_retry ${VENV_PYTHON} update_stock_daily_basic_info_daily.py >> "${LOG_DIR}/update_stock_daily_basic_info_daily_${DATE}.log" 2>&1; then
    log "[步骤6/34] ✅ 股票日基本交易指标数据 (update_stock_daily_basic_info_daily.py) 执行成功"
else
    log "[步骤6/34] ❌ 股票日基本交易指标数据 (update_stock_daily_basic_info_daily.py) 执行失败，停止任务"
    exit 1
fi

# 步骤7：个股MA5/MA30打标
log "[步骤7/34] 开始执行 个股MA5/MA30打标 (update_stock_daily_ma5_ma30.py)..."
if run_with_retry ${VENV_PYTHON} update_stock_daily_ma5_ma30.py >> "${LOG_DIR}/update_stock_daily_ma5_ma30_${DATE}.log" 2>&1; then
    log "[步骤7/34] ✅ 个股MA5/MA30打标 (update_stock_daily_ma5_ma30.py) 执行成功"
else
    log "[步骤7/34] ❌ 个股MA5/MA30打标 (update_stock_daily_ma5_ma30.py) 执行失败，停止任务"
    exit 1
fi

# 步骤8：个股布林轨BOLL（基于 stock_daily_t 自算：前复权 + 20根窗口 + 断档过滤 + 增量更新）
# 依赖步骤4已写入 qfq_adj_factor；除权除息后脚本自动识别并全量重算该股历史
log "[步骤8/34] 开始执行 个股布林轨BOLL (update_stock_daily_boll.py)..."
if run_with_retry ${VENV_PYTHON} update_stock_daily_boll.py >> "${LOG_DIR}/update_stock_daily_boll_${DATE}.log" 2>&1; then
    log "[步骤8/34] ✅ 个股布林轨BOLL (update_stock_daily_boll.py) 执行成功"
else
    log "[步骤8/34] ❌ 个股布林轨BOLL (update_stock_daily_boll.py) 执行失败，停止任务"
    exit 1
fi

# 步骤9：个股turning_point打标
log "[步骤9/34] 开始执行 个股turning_point打标 (update_stock_daily_turning_point.py)..."
if run_with_retry ${VENV_PYTHON} update_stock_daily_turning_point.py >> "${LOG_DIR}/update_stock_daily_turning_point_${DATE}.log" 2>&1; then
    log "[步骤9/34] ✅ 个股turning_point打标 (update_stock_daily_turning_point.py) 执行成功"
else
    log "[步骤9/34] ❌ 个股turning_point打标 (update_stock_daily_turning_point.py) 执行失败，停止任务"
    exit 1
fi

# 步骤10：股票技术面指标数据
log "[步骤10/34] 开始执行 股票技术面指标数据 (update_stock_daily_factor.py)..."
if run_with_retry ${VENV_PYTHON} update_stock_daily_factor.py >> "${LOG_DIR}/update_stock_daily_factor_${DATE}.log" 2>&1; then
    log "[步骤10/34] ✅ 股票技术面指标数据 (update_stock_daily_factor.py) 执行成功"
else
    log "[步骤10/34] ❌ 股票技术面指标数据 (update_stock_daily_factor.py) 执行失败，停止任务"
    exit 1
fi

# 步骤11：全市场短线强弱得分回填
log "[步骤11/34] 开始执行 全市场短线强弱得分回填 (update_stock_daily_short_strength.py)..."
if run_with_retry ${VENV_PYTHON} update_stock_daily_short_strength.py >> "${LOG_DIR}/update_stock_daily_short_strength_${DATE}.log" 2>&1; then
    log "[步骤11/34] ✅ 全市场短线强弱得分回填 (update_stock_daily_short_strength.py) 执行成功"
else
    log "[步骤11/34] ❌ 全市场短线强弱得分回填 (update_stock_daily_short_strength.py) 执行失败，停止任务"
    exit 1
fi

# 步骤12：沪深交易所市场总貌数据
log "[步骤12/34] 开始执行 沪深交易所市场总貌数据 (update_exchange_market_overview.py)..."
if run_with_retry ${VENV_PYTHON} update_exchange_market_overview.py >> "${LOG_DIR}/update_exchange_market_overview_${DATE}.log" 2>&1; then
    log "[步骤12/34] ✅ 沪深交易所市场总貌数据 (update_exchange_market_overview.py) 执行成功"
else
    log "[步骤12/34] ❌ 沪深交易所市场总貌数据 (update_exchange_market_overview.py) 执行失败，停止任务"
    exit 1
fi

# 步骤13：核心指数日K线（上证指数/科创50/创业板指/中证全指）
# 注意：必须先于步骤14执行——回测指标回填依赖 index_daily_t 当日指数收盘计算 T+10 同期指数涨幅
log "[步骤13/34] 开始执行 核心指数日K线 (update_market_index_daily.py)..."
if run_with_retry ${VENV_PYTHON} update_market_index_daily.py >> "${LOG_DIR}/update_market_index_daily_${DATE}.log" 2>&1; then
    log "[步骤13/34] ✅ 核心指数日K线 (update_market_index_daily.py) 执行成功"
else
    log "[步骤13/34] ❌ 核心指数日K线 (update_market_index_daily.py) 执行失败，停止任务"
    exit 1
fi

# 步骤14：ETF日线行情数据
# 批量模式：按交易日1次接口调用，15点前自动取上一交易日
log "[步骤14/34] 开始执行 ETF日线行情数据 (update_etf_daily.py)..."
if run_with_retry ${VENV_PYTHON} update_etf_daily.py >> "${LOG_DIR}/update_etf_daily_${DATE}.log" 2>&1; then
    log "[步骤14/34] ✅ ETF日线行情数据 (update_etf_daily.py) 执行成功"
else
    log "[步骤14/34] ❌ ETF日线行情数据 (update_etf_daily.py) 执行失败，停止任务"
    exit 1
fi

# 步骤15：中金所股指期货多空持仓（官网盘后约16:15发布，前20名会员官方口径）
log "[步骤15/34] 开始执行 中金所股指期货多空持仓 (update_cffex_position.py)..."
if run_with_retry ${VENV_PYTHON} update_cffex_position.py >> "${LOG_DIR}/update_cffex_position_${DATE}.log" 2>&1; then
    log "[步骤15/34] ✅ 中金所股指期货多空持仓 (update_cffex_position.py) 执行成功"
else
    log "[步骤15/34] ❌ 中金所股指期货多空持仓 (update_cffex_position.py) 执行失败，停止任务"
    exit 1
fi

# 步骤16：选股结果 T+10 回测指标回填（依赖步骤4个股日线与步骤12指数日K线均已完成）
log "[步骤16/34] 开始执行 选股结果回测指标回填 (update_strategy_selected_stock_daily.py)..."
if run_with_retry ${VENV_PYTHON} update_strategy_selected_stock_daily.py >> "${LOG_DIR}/update_strategy_selected_stock_daily_${DATE}.log" 2>&1; then
    log "[步骤16/34] ✅ 选股结果回测指标回填 (update_strategy_selected_stock_daily.py) 执行成功"
else
    log "[步骤16/34] ❌ 选股结果回测指标回填 (update_strategy_selected_stock_daily.py) 执行失败，停止任务"
    exit 1
fi

# 步骤17：十大股东/十大流通股东数据更新
log "[步骤17/34] 开始执行 十大股东/十大流通股东数据 (update_stock_sharehold_top10.py)..."
if run_with_retry ${VENV_PYTHON} update_stock_sharehold_top10.py >> "${LOG_DIR}/update_stock_sharehold_top10_${DATE}.log" 2>&1; then
    log "[步骤17/34] ✅ 十大股东/十大流通股东数据 (update_stock_sharehold_top10.py) 执行成功"
else
    log "[步骤17/34] ❌ 十大股东/十大流通股东数据 (update_stock_sharehold_top10.py) 执行失败，停止任务"
    exit 1
fi

# 步骤18：核心宽基指数成分股涨跌统计（写入 index_breadth_daily_t）
log "[步骤18/34] 开始执行 指数成分股涨跌统计 (update_index_breadth.py)..."
if run_with_retry ${VENV_PYTHON} update_index_breadth.py >> "${LOG_DIR}/update_index_breadth_${DATE}.log" 2>&1; then
    log "[步骤18/34] ✅ 指数成分股涨跌统计 (update_index_breadth.py) 执行成功"
else
    log "[步骤18/34] ❌ 指数成分股涨跌统计 (update_index_breadth.py) 执行失败，停止任务"
    exit 1
fi

# 步骤19：股东人数
log "[步骤19/34] 开始执行 股东人数 (update_stock_sharehold_num.py)..."
if run_with_retry ${VENV_PYTHON} update_stock_sharehold_num.py >> "${LOG_DIR}/update_stock_sharehold_num_${DATE}.log" 2>&1; then
    log "[步骤19/34] ✅ 股东人数 (update_stock_sharehold_num.py) 执行成功"
else
    log "[步骤19/34] ❌ 股东人数 (update_stock_sharehold_num.py) 执行失败，停止任务"
    exit 1
fi

log "========== 第二批任务：选股策略 =========="

# 步骤20：近120日区间突破策略
log "[步骤20/34] 开始执行 近120日区间突破策略 (select_newhigh_in_120d.py)..."
if run_with_retry ${VENV_PYTHON} select_newhigh_in_120d.py >> "${LOG_DIR}/select_newhigh_in_120d_${DATE}.log" 2>&1; then
    log "[步骤20/34] ✅ 近120日区间突破策略 (select_newhigh_in_120d.py) 执行成功"
else
    log "[步骤20/34] ❌ 近120日区间突破策略 (select_newhigh_in_120d.py) 执行失败，停止任务"
    exit 1
fi

# 步骤21：当日涨停股票策略
log "[步骤21/34] 开始执行 当日涨停股票策略 (select_limitup_1d.py)..."
if run_with_retry ${VENV_PYTHON} select_limitup_1d.py >> "${LOG_DIR}/select_limitup_1d_${DATE}.log" 2>&1; then
    log "[步骤21/34] ✅ 当日涨停股票策略 (select_limitup_1d.py) 执行成功"
else
    log "[步骤21/34] ❌ 当日涨停股票策略 (select_limitup_1d.py) 执行失败，停止任务"
    exit 1
fi

# 步骤22：二浪日线选股策略
log "[步骤22/34] 开始执行 二浪日线选股策略 (select_2wave_daily.py)..."
if run_with_retry ${VENV_PYTHON} select_2wave_daily.py >> "${LOG_DIR}/select_2wave_daily_${DATE}.log" 2>&1; then
    log "[步骤22/34] ✅ 二浪日线选股策略 (select_2wave_daily.py) 执行成功"
else
    log "[步骤22/34] ❌ 二浪日线选股策略 (select_2wave_daily.py) 执行失败，停止任务"
    exit 1
fi

# 步骤23：底部反弹选股策略
log "[步骤23/34] 开始执行 底部反弹选股策略 (select_bottom_bounce.py)..."
if run_with_retry ${VENV_PYTHON} select_bottom_bounce.py >> "${LOG_DIR}/select_bottom_bounce_${DATE}.log" 2>&1; then
    log "[步骤23/34] ✅ 底部反弹选股策略 (select_bottom_bounce.py) 执行成功"
else
    log "[步骤23/34] ❌ 底部反弹选股策略 (select_bottom_bounce.py) 执行失败，停止任务"
    exit 1
fi

# 步骤24：高换手率选股策略
log "[步骤24/34] 开始执行 高换手率选股策略 (select_high_exchange.py)..."
if run_with_retry ${VENV_PYTHON} select_high_exchange.py >> "${LOG_DIR}/select_high_exchange_${DATE}.log" 2>&1; then
    log "[步骤24/34] ✅ 高换手率选股策略 (select_high_exchange.py) 执行成功"
else
    log "[步骤24/34] ❌ 高换手率选股策略 (select_high_exchange.py) 执行失败，停止任务"
    exit 1
fi

# 步骤25：波浪理论 2浪末/3浪初 选股（扫描市值100~1000亿、成交额≥5亿的中盘股）
log "[步骤25/34] 开始执行 波浪理论2浪末/3浪初选股 (select_wave23_scanner.py)..."
if run_with_retry ${VENV_PYTHON} select_wave23_scanner.py db >> "${LOG_DIR}/select_wave23_scanner_${DATE}.log" 2>&1; then
    log "[步骤25/34] ✅ 波浪理论2浪末/3浪初选股 (select_wave23_scanner.py) 执行成功"
else
    log "[步骤25/34] ❌ 波浪理论2浪末/3浪初选股 (select_wave23_scanner.py) 执行失败，停止任务"
    exit 1
fi

# 步骤26：30日均线斜率选股（近40日两段MA30斜率均在0~0.1 + 近3日至少一日涨幅>5%）
log "[步骤26/34] 开始执行 30日均线斜率选股 (select_ma30_xielv.py)..."
if run_with_retry ${VENV_PYTHON} select_ma30_xielv.py >> "${LOG_DIR}/select_ma30_xielv_${DATE}.log" 2>&1; then
    log "[步骤26/34] ✅ 30日均线斜率选股 (select_ma30_xielv.py) 执行成功"   
else
    log "[步骤26/34] ❌ 30日均线斜率选股 (select_ma30_xielv.py) 执行失败，停止任务"
    exit 1
fi

log "========== 第三批任务：选股结果回测回填 =========="

# 步骤27：选股结果回测回填
log "[步骤27/34] 开始执行 选股结果回测回填 (backtest_strategy_results.py)..."
if run_with_retry ${VENV_PYTHON} backtest_strategy_results.py >> "${LOG_DIR}/backtest_strategy_results_${DATE}.log" 2>&1; then
    log "[步骤27/34] ✅ 选股结果回测回填 (backtest_strategy_results.py) 执行成功"
else
    log "[步骤27/34] ❌ 选股结果回测回填 (backtest_strategy_results.py) 执行失败，停止任务"
    exit 1
fi

# 步骤28：策略结果分析统计
log "[步骤28/34] 开始执行 策略结果分析统计 (calc_strategy_selected_stock_daily.py)..."
if run_with_retry ${VENV_PYTHON} calc_strategy_selected_stock_daily.py >> "${LOG_DIR}/calc_strategy_selected_stock_daily_${DATE}.log" 2>&1; then
    log "[步骤28/34] ✅ 策略结果分析统计 (calc_strategy_selected_stock_daily.py) 执行成功"
else
    log "[步骤28/34] ❌ 策略结果分析统计 (calc_strategy_selected_stock_daily.py) 执行失败，停止任务"
    exit 1
fi

log "========== 第四批任务：报告生成 =========="

# 步骤29：大盘指标体系
log "[步骤29/34] 开始执行 大盘指标体系 (report_market_overview_metrix.py)..."
if run_with_retry ${VENV_PYTHON} report_market_overview_metrix.py >> "${LOG_DIR}/report_market_overview_metrix_${DATE}.log" 2>&1; then
    log "[步骤29/34] ✅ 大盘指标体系 (report_market_overview_metrix.py) 执行成功"
else
    log "[步骤29/34] ❌ 大盘指标体系 (report_market_overview_metrix.py) 执行失败，停止任务"
    exit 1
fi

# 步骤30：行业短线热度分析
log "[步骤30/34] 开始执行 行业短线热度分析 (calc_industry_heat_daily.py)..."
if run_with_retry ${VENV_PYTHON} calc_industry_heat_daily.py >> "${LOG_DIR}/calc_industry_heat_daily_${DATE}.log" 2>&1; then
    log "[步骤30/34] ✅ 行业短线热度分析 (calc_industry_heat_daily.py) 执行成功"
else
    log "[步骤30/34] ❌ 行业短线热度分析 (calc_industry_heat_daily.py) 执行失败，停止任务"
    exit 1
fi

log "========== 第五批任务：任务与数据监控 =========="

# 步骤31：股票监控预警扫描（读取监控规则，按最新交易日行情判断是否触发并写预警日志）
log "[步骤31/34] 开始执行 股票监控预警扫描 (monitor_stock_trigger_rule.py)..."
if run_with_retry ${VENV_PYTHON} monitor_stock_trigger_rule.py >> "${LOG_DIR}/monitor_stock_trigger_rule_${DATE}.log" 2>&1; then
    log "[步骤31/34] ✅ 股票监控预警扫描 (monitor_stock_trigger_rule.py) 执行成功"
else
    log "[步骤31/34] ❌ 股票监控预警扫描 (monitor_stock_trigger_rule.py) 执行失败，停止任务"
    exit 1
fi

# 步骤32：数据更新监控
log "[步骤32/34] 开始执行 数据更新监控 (monitor_data_update_complete.py)..."
if run_with_retry ${VENV_PYTHON} monitor_data_update_complete.py >> "${LOG_DIR}/monitor_data_update_complete_${DATE}.log" 2>&1; then
    log "[步骤32/34] ✅ 数据更新监控 (monitor_data_update_complete.py) 执行成功"
else
    log "[步骤32/34] ❌ 数据更新监控 (monitor_data_update_complete.py) 执行失败，停止任务"
    exit 1
fi

# 步骤33：任务运行监控
log "[步骤33/34] 开始执行 任务运行监控 (monitor_run_daily_tasks_complete.py)..."
if run_with_retry ${VENV_PYTHON} monitor_run_daily_tasks_complete.py >> "${LOG_DIR}/monitor_run_daily_tasks_complete_${DATE}.log" 2>&1; then
    log "[步骤33/34] ✅ 任务运行监控 (monitor_run_daily_tasks_complete.py) 执行成功"
else
    log "[步骤33/34] ❌ 任务运行监控 (monitor_run_daily_tasks_complete.py) 执行失败，停止任务"
    exit 1
fi

log "========== 第六批任务：删除历史分析报告 =========="


# 步骤34：删除历史分析报告
log "[步骤34/34] 开始执行 删除历史分析报告 (delete_stock_analysis_report_before_3d.py)..."
if run_with_retry ${VENV_PYTHON} delete_stock_analysis_report_before_3d.py >> "${LOG_DIR}/delete_stock_analysis_report_before_3d_${DATE}.log" 2>&1; then
    log "[步骤34/34] ✅ 删除历史分析报告 (delete_stock_analysis_report_before_3d.py) 执行成功"
else
    log "[步骤34/34] ❌ 删除历史分析报告 (delete_stock_analysis_report_before_3d.py) 执行失败，停止任务"
    exit 1
fi


log "=========================================="
log "🎉 所有任务执行完成！"
log "=========================================="

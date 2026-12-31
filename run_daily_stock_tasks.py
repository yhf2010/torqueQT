#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
每日股票分析任务编排（run_daily_stock_tasks.py）

功能：run_daily_stock_tasks.sh 的 Python 版本，任务清单、执行顺序、批次划分、
依赖关系、日志格式、单实例锁、失败重试与退出码完全对齐，可互相替换。

任务编排（共 36 步 / 6 批）：

  第一批 数据更新（顺序执行，后一步依赖前一步写库结果）
    步骤1  指数日交易数据              update_stock_index_daily.py
    步骤2  股指期货日交易数据          update_stock_index_future_daily.py
    步骤3  融资融券数据                update_rzrq_ye_daily.py
    步骤4  个股交易数据                update_stock_daily.py                （写入 qfq_adj_factor）
    步骤5  股票基础信息                update_stock_info_daily.py
    步骤6  股票日基本交易指标数据      update_stock_daily_basic_info_daily.py（total_mv/circ_mv 万元）
    步骤7  个股MA5/MA30打标            update_stock_daily_ma5_ma30.py
    步骤8  个股布林轨BOLL              update_stock_daily_boll.py           （依赖步骤4复权因子）
    步骤9  个股turning_point打标       update_stock_daily_turning_point.py
    步骤10 股票技术面指标数据          update_stock_daily_factor.py
    步骤11 全市场短线强弱得分回填      update_stock_daily_short_strength.py
    步骤12 沪深交易所市场总貌数据      update_exchange_market_overview.py
    步骤13 核心指数日K线               update_market_index_daily.py         （须先于步骤29回测）
    步骤14 ETF日线行情数据             update_etf_daily.py
    步骤15 中金所股指期货多空持仓      update_cffex_position.py
    步骤16 选股结果回测指标回填        update_strategy_selected_stock_daily.py（依赖步骤4、13）
    步骤17 十大股东/十大流通股东数据   update_stock_sharehold_top10.py
    步骤18 指数成分股涨跌统计          update_index_breadth.py
    步骤19 股东人数                    update_stock_sharehold_num.py
    步骤20 公募基金持仓数据            update_public_fund_stock.py          （仅 4/8/10 月末）
    步骤21 公募基金份额数据            update_public_fund_share.py          （仅 4/8/10 月末）
    步骤22 训练数据月度拉取            pull_*_history_data_as_csv.py        （仅每月 1 日/13 日）

  第二批 选股策略（依赖第一批行情与指标全部完成）
    步骤23~28 近120日新高/放量涨停回调/二浪日线/底部反弹/MA30走平/V型反转

  第三批 选股结果回测回填
    步骤29 选股结果回测回填            backtest_strategy_results.py
    步骤30 策略结果分析统计            calc_strategy_selected_stock_daily.py

  第四批 报告生成
    步骤31 大盘指标体系                report_market_overview_metrix.py
    步骤32 行业短线热度分析            calc_industry_heat_daily.py

  第五批 任务与数据监控
    步骤33 股票监控预警扫描            monitor_stock_trigger_rule.py
    步骤34 数据更新监控                monitor_data_update_complete.py
    步骤35 任务运行监控                monitor_run_daily_tasks_complete.py

  第六批 删除历史分析报告
    步骤36 删除历史分析报告            delete_stock_analysis_report_before_3d.py

运行状态标记（与 sh 版本一致，供「任务与数据监控」页判断“运行中”是否真实）：
  cron_logs/.run.lock                单实例锁目录（mkdir 原子性）
  cron_logs/daily_stock.pid          首行 pid、次行 run_id
  cron_logs/daily_stock.heartbeat    每 30 秒刷新 mtime
  cron_logs/daily_stock.finished     正常/异常退出时写入本轮 run_id
  cron_logs/daily_stock_<run_id>.log 编排日志（每步开始/成功/失败/重试）
  cron_logs/<script>_<run_id>.log    各步骤自身的输出

失败重试：任一步骤失败后等待 RETRY_INTERVAL_SECONDS（默认 60 秒）重试，
  最多重试 MAX_RETRY_TIMES（默认 3）次；仍失败则记录后停止并 exit 1。

退出码：0 全部成功 / 1 有步骤失败（已停止） / 3 上一轮仍在运行，本轮跳过
  （3 是为了让「一键执行」显示“已跳过”而不是“成功”）

用法：
  .venv/bin/python run_daily_stock_tasks.py
  RETRY_INTERVAL_SECONDS=10 MAX_RETRY_TIMES=1 .venv/bin/python run_daily_stock_tasks.py
"""

import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta

# 与 sh 版 export PYTHONIOENCODING=utf-8 对齐：Windows 控制台默认 GBK，
# 日志里的 ✅/❌/🎉 会触发 UnicodeEncodeError 直接中断整轮任务
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding='utf-8', errors='replace')
    except (AttributeError, ValueError):
        pass

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = os.path.join(BASE_DIR, 'cron_logs')

# 与 sh 版本一致的运行期标记文件
LOCK_DIR = os.path.join(LOG_DIR, '.run.lock')
RUN_PID_FILE = os.path.join(LOG_DIR, 'daily_stock.pid')
HEARTBEAT_FILE = os.path.join(LOG_DIR, 'daily_stock.heartbeat')
FINISHED_FILE = os.path.join(LOG_DIR, 'daily_stock.finished')

RUN_ID = datetime.now().strftime('%Y%m%d_%H%M%S')
LOG_FILE = os.path.join(LOG_DIR, 'daily_stock_%s.log' % RUN_ID)
SKIPPED_FILE = os.path.join(LOG_DIR, 'daily_stock_skipped_%s.log' % datetime.now().strftime('%Y%m%d'))

RETRY_INTERVAL_SECONDS = int(os.environ.get('RETRY_INTERVAL_SECONDS') or 60)
MAX_RETRY_TIMES = int(os.environ.get('MAX_RETRY_TIMES') or 3)

# 公募基金披露节奏：一季报/半年报/三季报披露完成后才有新数据，其余日期跳过同步
FUND_SYNC_DAYS = ('0430', '0831', '1031')

# 训练数据（回测用 CSV）每月 1 日与 13 日各拉一次上一个自然月；13 日那次用于补拉修正
TRAIN_SYNC_DAYS = ('01', '13')
TRAIN_PULL_MARK = '__train_pull__'
TRAIN_PULL_SCRIPTS = ('pull_stock_basic_history_data_as_csv.py',
                      'pull_stock_history_data_as_csv.py',
                      'pull_index_history_data_as_csv.py')

# 跨平台虚拟环境解释器：Windows venv 为 .venv/Scripts/python.exe，类 Unix 为 .venv/bin/python3
_win_py = os.path.join(BASE_DIR, '.venv', 'Scripts', 'python.exe')
VENV_PYTHON = _win_py if os.path.isfile(_win_py) else os.path.join(BASE_DIR, '.venv', 'bin', 'python3')
if not os.path.isfile(VENV_PYTHON):
    VENV_PYTHON = sys.executable

# 步骤清单：(步骤号, 任务名, 脚本, 附加参数, 所属批次, 是否仅月末执行)
# 顺序即依赖顺序，与 run_daily_stock_tasks.sh 完全一致
STEPS = [
    (1, '指数日交易数据', 'update_stock_index_daily.py', [], 1, False),
    (2, '股指期货日交易数据', 'update_stock_index_future_daily.py', [], 1, False),
    (3, '融资融券数据', 'update_rzrq_ye_daily.py', [], 1, False),
    (4, '个股交易数据', 'update_stock_daily.py', [], 1, False),
    (5, '股票基础信息', 'update_stock_info_daily.py', [], 1, False),
    (6, '股票日基本交易指标数据', 'update_stock_daily_basic_info_daily.py', [], 1, False),
    (7, '个股MA5/MA30打标', 'update_stock_daily_ma5_ma30.py', [], 1, False),
    (8, '个股布林轨BOLL', 'update_stock_daily_boll.py', [], 1, False),
    (9, '个股turning_point打标', 'update_stock_daily_turning_point.py', [], 1, False),
    (10, '股票技术面指标数据', 'update_stock_daily_factor.py', [], 1, False),
    (11, '全市场短线强弱得分回填', 'update_stock_daily_short_strength.py', [], 1, False),
    (12, '沪深交易所市场总貌数据', 'update_exchange_market_overview.py', [], 1, False),
    (13, '核心指数日K线', 'update_market_index_daily.py', [], 1, False),
    (14, 'ETF日线行情数据', 'update_etf_daily.py', [], 1, False),
    (15, '中金所股指期货多空持仓', 'update_cffex_position.py', [], 1, False),
    (16, '选股结果回测指标回填', 'update_strategy_selected_stock_daily.py', [], 1, False),
    (17, '十大股东/十大流通股东数据', 'update_stock_sharehold_top10.py', [], 1, False),
    (18, '指数成分股涨跌统计', 'update_index_breadth.py', [], 1, False),
    (19, '股东人数', 'update_stock_sharehold_num.py', [], 1, False),
    # --periods 2 同时回补上一季度：4/30 那次会补上年报（1231），否则年报持仓永远不会被自动同步
    (20, '公募基金持仓数据', 'update_public_fund_stock.py', ['--periods', '2'], 1, True),
    (21, '公募基金份额数据', 'update_public_fund_share.py', [], 1, True),
    (22, '训练数据月度拉取', TRAIN_PULL_MARK, [], 1, False),
    (23, '近120日区间突破策略', 'select_newhigh_in_120d.py', [], 2, False),
    (24, '当日涨停股票策略', 'select_limitup_1d.py', [], 2, False),
    (25, '二浪日线选股策略', 'select_2wave_daily.py', [], 2, False),
    (26, '底部反弹选股策略', 'select_bottom_bounce.py', [], 2, False),
    (27, '40日ma30走平选股', 'select_ma30_smooth_40d.py', [], 2, False),
    (28, 'V型反转选股策略', 'select_v_reverse.py', [], 2, False),
    (29, '选股结果回测回填', 'backtest_strategy_results.py', [], 3, False),
    (30, '策略结果分析统计', 'calc_strategy_selected_stock_daily.py', [], 3, False),
    (31, '大盘指标体系', 'report_market_overview_metrix.py', [], 4, False),
    (32, '行业短线热度分析', 'calc_industry_heat_daily.py', [], 4, False),
    (33, '股票监控预警扫描', 'monitor_stock_trigger_rule.py', [], 5, False),
    (34, '数据更新监控', 'monitor_data_update_complete.py', [], 5, False),
    (35, '任务运行监控', 'monitor_run_daily_tasks_complete.py', [], 5, False),
    (36, '删除历史分析报告', 'delete_stock_analysis_report_before_3d.py', [], 6, False),
]

# 批次横幅（批次号 → 名称），日志正文格式与 sh 版本一致，供监控页解析
BATCH_NAMES = {
    1: ('第一批', '数据更新'),
    2: ('第二批', '选股策略'),
    3: ('第三批', '选股结果回测回填'),
    4: ('第四批', '报告生成'),
    5: ('第五批', '任务与数据监控'),
    6: ('第六批', '删除历史分析报告'),
}

_heartbeat_stop = threading.Event()
_heartbeat_thread = None          # 心跳线程句柄：退出前 join，避免它把已删除的心跳文件重新建出来
_log_lock = threading.Lock()


def log(message):
    """按 sh 版本格式输出日志：带时间戳同时写 stdout 与本轮编排日志。"""
    line = '[%s] %s' % (datetime.now().strftime('%Y-%m-%d %H:%M:%S'), message)
    with _log_lock:
        print(line, flush=True)
        try:
            with open(LOG_FILE, 'a', encoding='utf-8') as f:
                f.write(line + '\n')
        except OSError:
            pass


# ---------------------------------------------------------------- 运行锁与心跳
def acquire_run_lock():
    """单实例锁：mkdir 原子创建；心跳过期视为上一轮已中断，清掉陈旧锁后重试。"""
    try:
        os.mkdir(LOCK_DIR)
        return True
    except FileExistsError:
        pass
    except OSError:
        return False
    try:
        hb = os.path.getmtime(HEARTBEAT_FILE)
    except OSError:
        hb = 0
    if hb and (time.time() - hb) < 120:
        return False
    shutil.rmtree(LOCK_DIR, ignore_errors=True)
    try:
        os.mkdir(LOCK_DIR)
        return True
    except OSError:
        return False


def _touch(path):
    try:
        with open(path, 'a', encoding='utf-8'):
            pass
        os.utime(path, None)
    except OSError:
        pass


def _heartbeat_loop():
    while not _heartbeat_stop.is_set():
        _touch(HEARTBEAT_FILE)
        if _heartbeat_stop.wait(30):    # 已请求退出：不再刷新心跳，避免清理后又建出文件
            break


def cleanup_run_state():
    """退出清理：停心跳（等线程真正退出）、写结束标记、删 pid/心跳、释放锁。"""
    _heartbeat_stop.set()
    # 必须先 join 再删文件：否则线程可能正卡在 _touch 里，删除后又被它重新创建出心跳文件
    if _heartbeat_thread is not None and _heartbeat_thread.is_alive():
        _heartbeat_thread.join(timeout=5)
    try:
        with open(FINISHED_FILE, 'w', encoding='utf-8') as f:
            f.write(RUN_ID + '\n')
    except OSError:
        pass
    for p in (RUN_PID_FILE, HEARTBEAT_FILE):
        try:
            os.remove(p)
        except OSError:
            pass
    try:
        os.rmdir(LOCK_DIR)
    except OSError:
        pass


def clean_old_logs(days=7):
    """只清理 7 天前的历史日志（不删目录，避免误删其它正在写入的日志）。"""
    cutoff = time.time() - days * 86400
    try:
        names = os.listdir(LOG_DIR)
    except OSError:
        return
    for name in names:
        if not name.endswith('.log'):
            continue
        path = os.path.join(LOG_DIR, name)
        try:
            if os.path.isfile(path) and os.path.getmtime(path) < cutoff:
                os.remove(path)
        except OSError:
            pass


# ---------------------------------------------------------------- 步骤执行
def _child_env():
    env = os.environ.copy()
    # 强制子进程 UTF-8 输出：Windows 默认 GBK 会让日志里的中文/emoji 触发 UnicodeEncodeError
    env['PYTHONIOENCODING'] = 'utf-8'
    env['PYTHONUTF8'] = '1'
    return env


def run_script_once(script, args):
    """执行一次脚本，输出追加到 <script>_<run_id>.log，返回是否成功。"""
    detail_log = os.path.join(LOG_DIR, '%s_%s.log' % (os.path.splitext(script)[0], RUN_ID))
    cmd = [VENV_PYTHON, script] + list(args)
    try:
        with open(detail_log, 'a', encoding='utf-8') as f:
            proc = subprocess.run(cmd, cwd=BASE_DIR, stdout=f,
                                  stderr=subprocess.STDOUT, env=_child_env())
        return proc.returncode == 0
    except OSError as e:
        try:
            with open(detail_log, 'a', encoding='utf-8') as f:
                f.write('❌ 启动失败: %s\n' % e)
        except OSError:
            pass
        return False


def run_with_retry(script, args):
    """失败重试：最多 MAX_RETRY_TIMES 次；超限记录后返回 False（调用侧停止任务）。"""
    retry_no = 0
    while True:
        if run_script_once(script, args):
            return True
        if retry_no >= MAX_RETRY_TIMES:
            log('任务 %s 已重试 %d 次仍失败，达到最大重试次数 %d，放弃执行'
                % (script, retry_no, MAX_RETRY_TIMES))
            return False
        retry_no += 1
        log('任务 %s 执行失败，%d 秒后进行第 %d/%d 次自动重试'
            % (script, RETRY_INTERVAL_SECONDS, retry_no, MAX_RETRY_TIMES))
        time.sleep(RETRY_INTERVAL_SECONDS)


def fund_sync_day():
    """今天是否为公募基金的同步日（4/8/10 月末）。"""
    return datetime.now().strftime('%m%d') in FUND_SYNC_DAYS


def train_pull_day():
    """今天是否为训练数据拉取日（每月 1 日 / 13 日）。"""
    return datetime.now().strftime('%d') in TRAIN_SYNC_DAYS


def prev_month_range():
    """上一个自然月的起止日期（YYYYMMDD），用于月度训练数据拉取。"""
    first = datetime.now().replace(day=1).date()
    last = first - timedelta(days=1)
    return last.replace(day=1).strftime('%Y%m%d'), last.strftime('%Y%m%d')


def run_train_pull(no, total):
    """步骤22：拉取上一个自然月的训练数据（3 个 pull 脚本依次执行，任一失败即停止）。"""
    start, end = prev_month_range()
    log('[步骤%d/%d] 训练数据区间：%s ~ %s' % (no, total, start, end))
    for script in TRAIN_PULL_SCRIPTS:
        log('[步骤%d/%d] 开始执行 %s（%s~%s）...' % (no, total, script, start, end))
        if not run_with_retry(script, ['--start', start, '--end', end, '--overwrite']):
            return False
        log('[步骤%d/%d] ✅ %s 执行成功' % (no, total, script))
    return True


def main():
    global _heartbeat_thread
    # 先建日志目录再取锁：锁目录在 cron_logs 下，父目录不存在会让 mkdir 失败并被误判为“上一轮仍在运行”
    os.makedirs(LOG_DIR, exist_ok=True)
    if not acquire_run_lock():
        msg = '[%s] 上一轮任务仍在运行（心跳未过期），本次跳过执行' % \
              datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        try:
            with open(SKIPPED_FILE, 'a', encoding='utf-8') as f:
                f.write(msg + '\n')
        except OSError:
            pass
        print(msg, flush=True)      # 同时写到 stdout，供「一键执行」日志与状态展示
        return 3                    # 3 = 跳过（区别于 0 成功 / 1 失败）

    try:
        with open(RUN_PID_FILE, 'w', encoding='utf-8') as f:
            f.write('%d\n%s\n' % (os.getpid(), RUN_ID))
    except OSError as e:
        # pid 文件写不了（目录只读等）：立刻释放刚拿到的锁，否则残留锁会挡住后续调度
        log('❌ 写入运行状态文件失败（%s）：%s' % (RUN_PID_FILE, e))
        cleanup_run_state()
        return 1
    _touch(HEARTBEAT_FILE)
    _heartbeat_thread = threading.Thread(target=_heartbeat_loop, daemon=True)
    _heartbeat_thread.start()
    clean_old_logs()

    total = len(STEPS)
    current_batch = None
    try:
        log('==========================================')
        log('开始执行每日股票分析任务')
        log('==========================================')

        for no, name, script, args, batch, month_end_only in STEPS:
            if batch != current_batch:
                current_batch = batch
                prefix, title = BATCH_NAMES[batch]
                log('========== %s任务：%s ==========' % (prefix, title))

            script_label = ('pull_*_history_data_as_csv.py'
                            if script == TRAIN_PULL_MARK else script)
            log('[步骤%d/%d] 开始执行 %s (%s)...' % (no, total, name, script_label))

            if month_end_only and not fund_sync_day():
                log('[步骤%d/%d] ✅ %s (%s) 执行成功（非4/8/10月末，跳过同步）'
                    % (no, total, name, script_label))
                continue

            if script == TRAIN_PULL_MARK:
                if not train_pull_day():
                    log('[步骤%d/%d] ✅ %s (%s) 执行成功（非每月1日/13日，跳过）'
                        % (no, total, name, script_label))
                    continue
                if not run_train_pull(no, total):
                    log('[步骤%d/%d] ❌ %s (%s) 执行失败，停止任务'
                        % (no, total, name, script_label))
                    return 1
                log('[步骤%d/%d] ✅ %s (%s) 执行成功' % (no, total, name, script_label))
                continue

            if not run_with_retry(script, args):
                log('[步骤%d/%d] ❌ %s (%s) 执行失败，停止任务' % (no, total, name, script_label))
                return 1

            log('[步骤%d/%d] ✅ %s (%s) 执行成功' % (no, total, name, script_label))

        log('==========================================')
        log('🎉 所有任务执行完成！')
        log('==========================================')
        return 0
    finally:
        cleanup_run_state()


if __name__ == '__main__':
    def _on_term(signum, frame):
        # 与 sh 版 trap 'exit 143' TERM 对齐：被 kill / launchctl 卸载时也要清理锁与 pid，避免残留锁挡住下一轮
        raise SystemExit(143)

    signal.signal(signal.SIGTERM, _on_term)
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
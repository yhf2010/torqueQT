#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
定时任务运行监控：解析 cron_logs 编排日志，并将运行记录写入 task_run_log_t 表。

架构说明：
  - 本模块负责「日志解析」+「数据库写入」，不涉及 HTTP 请求/响应。
  - app.py 的 /api/cron_tasks 接口调用 parse_cron_run() 获取解析结果。
  - write_run_log() 将解析结果持久化到 task_run_log_t 表。
  - 独立运行时写入最新运行记录后，滚动删除更早交易日的记录（仅保留最近
    KEEP_TRADE_DAYS=1 个交易日，running/pending 记录保留）。
  - app.py 的 /api/cron_run 手动触发接口调用 get_allowed_scripts() 做白名单校验。
  - 状态判定以编排进程的心跳为证（cron_logs/daily_stock.pid/.heartbeat/.finished），
    进程被中断（kill/崩溃/关机）的批次不再误报“运行中”，而是标记为 aborted。

用法：
  # 从 app.py 导入
  from monitor_run_daily_tasks_complete import parse_cron_run, write_run_log, get_allowed_scripts

  # 独立运行（解析并写入数据库）
  python monitor_run_daily_tasks_complete.py
"""

import difflib
import glob
import os
import re
import sys
import time
from datetime import datetime

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

# ---------------------------------------------------------------------------
# 路径与正则常量
# ---------------------------------------------------------------------------
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CRON_LOG_DIR = os.path.join(BASE_DIR, 'cron_logs')
MANUAL_LOG_DIR = os.path.join(BASE_DIR, 'manual_logs')
DAILY_SH_PATH = os.path.join(BASE_DIR, 'run_daily_stock_tasks.sh')
DAILY_PY_PATH = os.path.join(BASE_DIR, 'run_daily_stock_tasks.py')
# 例行任务清单来源：优先 Python 编排（Windows 无需 bash），缺失时回退 shell 编排
DAILY_SCRIPT_PATH = DAILY_PY_PATH if os.path.isfile(DAILY_PY_PATH) else DAILY_SH_PATH

# 编排脚本运行期写入的状态标记（run_daily_stock_tasks.py/.sh 启动时创建、退出时清理），
# 用于判断“运行中”是否真实：进程被中断后标记会缺失/过期，页面不再永久显示运行中。
RUN_PID_FILE = os.path.join(CRON_LOG_DIR, 'daily_stock.pid')
HEARTBEAT_FILE = os.path.join(CRON_LOG_DIR, 'daily_stock.heartbeat')
FINISHED_FILE = os.path.join(CRON_LOG_DIR, 'daily_stock.finished')
RUN_ALIVE_SECONDS = 120          # 心跳文件超过该秒数未刷新 → 判定进程已不在
LEGACY_STALE_SECONDS = 15 * 60   # 老日志无心跳文件时的兜底：日志 15 分钟无写入即视为中断

# task_run_log_t 滚动保留的交易日数：每次写入后删除更早交易日（按 stock_daily_t 交易日历）的记录
KEEP_TRADE_DAYS = 1

_CRON_TS_LINE = re.compile(r'^\[(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\]\s?(?P<body>.*)$')
# 新格式：[步骤1/20] 开始执行 指数日交易数据 (update_stock_index_daily.py)...
_CRON_START = re.compile(
    r'^\[(?P<step>[^\]]+)\]\s?开始执行\s?(?P<task_name>[^\(]+?)\s?\((?P<script>[\w.]+\.py)\)\s?\.\.\.$'
)
# [步骤1/20] ✅ 指数日交易数据 (update_stock_index_daily.py) 执行成功
_CRON_END = re.compile(
    r'^\[(?P<step>[^\]]+)\]\s?[✅❌]\s?(?P<task_name>[^\(]+?)\s?\((?P<script>[\w.]+\.py)\)\s?执行(?P<result>成功|失败)'
)
# 批次横幅：========== 第一批任务：数据更新 ==========
# 兼容 log "..." 源码行（结尾带引号）与日志正文（结尾为 = 号）两种形式
_BATCH_MARK = re.compile(
    r'第(?P<num>[一二三四五六七八九十\d]+)批任务[：:]\s*(?P<name>[^=\n]+?)\s*(?:=+\s*)?"?\s*$'
)
# 批次切换：========== 第一批任务完成，开始第二批任务 ==========
_BATCH_TRANSITION = re.compile(
    r'第[一二三四五六七八九十\d]+批任务完成，\s*开始第(?P<next>[一二三四五六七八九十\d]+)批任务'
)
# 失败重试：任务 update_stock_daily.py 执行失败，60 秒后进行第 1/3 次自动重试
# 脚本已改为最多重试 MAX_RETRY_TIMES 次（日志形如 第 1/3 次），历史日志无 /N 也能兼容
_CRON_RETRY = re.compile(
    r'^任务\s+(?P<script>[\w.]+\.py)\s+执行失败[，,]\s*\d+\s*秒后进行第\s*(?P<num>\d+)'
    r'(?:/(?P<max>\d+))?\s*次自动重试'
)


# ---------------------------------------------------------------------------
# 一、白名单与清单：从编排脚本提取（优先 run_daily_stock_tasks.py，回退 .sh）
# ---------------------------------------------------------------------------

_py_meta_cache = None


def _daily_is_py():
    """当前例行任务清单来源是否为 Python 编排脚本。"""
    return DAILY_SCRIPT_PATH == DAILY_PY_PATH


def _load_py_meta():
    """ast 解析 run_daily_stock_tasks.py 的 STEPS / BATCH_NAMES（只读源码，不执行）。

    STEPS 元素：(步骤号, 任务名, 脚本, 附加参数, 批次号, 是否仅月末执行)
    BATCH_NAMES：{批次号: ('第一批', '数据更新')}
    """
    global _py_meta_cache
    if _py_meta_cache is not None:
        return _py_meta_cache
    import ast
    steps, batches = [], {}
    try:
        with open(DAILY_PY_PATH, encoding='utf-8') as f:
            tree = ast.parse(f.read())
        for node in tree.body:
            if not isinstance(node, ast.Assign) or len(node.targets) != 1:
                continue
            target = getattr(node.targets[0], 'id', None)
            if target == 'STEPS' and isinstance(node.value, ast.List):
                for elt in node.value.elts:
                    try:
                        steps.append([ast.literal_eval(x) for x in elt.elts])
                    except (ValueError, SyntaxError):
                        continue
            elif target == 'BATCH_NAMES' and isinstance(node.value, ast.Dict):
                for k, v in zip(node.value.keys, node.value.values):
                    try:
                        batches[ast.literal_eval(k)] = [ast.literal_eval(x) for x in v.elts]
                    except (ValueError, SyntaxError):
                        continue
    except (OSError, SyntaxError):
        pass
    _py_meta_cache = {'steps': steps, 'batches': batches}
    return _py_meta_cache


def get_allowed_scripts():
    """允许手动触发的任务脚本白名单：从编排脚本提取步骤里用到的脚本名。"""
    if _daily_is_py():
        return {s[2] for s in _load_py_meta()['steps'] if len(s) > 2}
    allowed = set()
    try:
        with open(DAILY_SH_PATH, encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if line.startswith('#'):
                    continue
                allowed.update(re.findall(r'([A-Za-z0-9_]+\.py)', line))
    except OSError:
        pass
    return allowed


# 从 shell 脚本注释中提取的 脚本名 → 任务名 映射缓存
_task_name_cache = None


def _load_task_names():
    """脚本名 → 任务名 的映射。

    .py 编排直接取 STEPS 的第 2/3 项；.sh 编排从注释行提取（# 步骤N：任务名称）。
    """
    global _task_name_cache
    if _task_name_cache is not None:
        return _task_name_cache

    if _daily_is_py():
        _task_name_cache = {s[2]: s[1] for s in _load_py_meta()['steps'] if len(s) > 2}
        return _task_name_cache

    _task_name_cache = {}
    current_name = None
    try:
        with open(DAILY_SH_PATH, encoding='utf-8') as f:
            for line in f:
                stripped = line.strip()
                # 注释行：# 步骤N：任务名称
                m = re.match(r'^#\s*步骤\d+[：:]\s*(.+)$', stripped)
                if m:
                    # 去掉注释里的补充说明括号，避免任务名变成
                    # “个股布林轨BOLL（基于 stock_daily_t 自算：前复权 + 20根窗口 ...）”
                    current_name = re.sub(r'[（(][^（()）]*[)）]\s*$', '',
                                          m.group(1)).strip() or m.group(1).strip()
                    continue
                # 非注释行：查找脚本名
                if current_name:
                    scripts = re.findall(r'([A-Za-z0-9_]+\.py)', stripped)
                    for s in scripts:
                        if s not in _task_name_cache:
                            _task_name_cache[s] = current_name
    except OSError:
        pass
    return _task_name_cache


def _lookup_task_name(script):
    """根据脚本名查任务名，未找到时返回 None。"""
    return _load_task_names().get(script)


# 从 shell 脚本中提取的 批次序号 → 批次名称 映射缓存
_batch_name_cache = None


def _load_batch_names():
    """批次序号 → 批次名称 的映射（.py 取 BATCH_NAMES，.sh 取 log 横幅/注释）。

    优先取脚本中 log 行的批次横幅（实际运行时输出到日志，如
    log "========== 第一批任务：数据更新 =========="），
    注释行（如 `# 第一批任务：数据更新（按顺序执行）`）仅作补充，
    并去掉名称尾部的（...）说明后缀；log 行的优先级高于注释行。
    """
    global _batch_name_cache
    if _batch_name_cache is not None:
        return _batch_name_cache

    if _daily_is_py():
        _batch_name_cache = {}
        for num, val in _load_py_meta()['batches'].items():
            # ('第一批', '数据更新') → 键取“一”（与日志里的批次序号一致）、值取“数据更新”
            label = str(val[0]) if val else ''
            m = re.match(r'^第(.+?)批$', label)
            _batch_name_cache[m.group(1) if m else str(num)] = (
                val[-1] if len(val) > 1 else label)
        return _batch_name_cache

    _batch_name_cache = {}
    try:
        with open(DAILY_SH_PATH, encoding='utf-8') as f:
            for line in f:
                stripped = line.strip()
                m = _BATCH_MARK.search(stripped)
                if not m:
                    continue
                num = m.group('num')
                if stripped.startswith('#'):
                    name = re.sub(r'（[^）]*）\s*$', '', m.group('name').strip()).strip()
                    _batch_name_cache.setdefault(num, name)
                else:
                    _batch_name_cache[num] = m.group('name').strip()
    except OSError:
        pass
    return _batch_name_cache


def _batch_name(num):
    """根据批次序号（如 '二'）查批次名称，未找到时返回 None。"""
    return _load_batch_names().get(num)


# ---------------------------------------------------------------------------
# 二、日志解析：从 cron_logs/daily_stock_*.log 提取任务运行记录
# ---------------------------------------------------------------------------

def _match_detail_logs(scripts, run_id):
    """把每个任务脚本名匹配到 cron_logs 中对应的明细日志文件。"""
    try:
        pool = [f for f in os.listdir(CRON_LOG_DIR)
                if f.endswith('.log') and run_id in f and not f.startswith('daily_stock_')]
    except OSError:
        return {}

    mapping = {}

    def stem_of(fname):
        return fname.replace(run_id, '').replace('.log', '').rstrip('_')

    # 1) 精确匹配
    for script in scripts:
        stem = script[:-3]
        for cand in (f'{stem}_{run_id}.log', f'{stem}{run_id}.log'):
            if cand in pool:
                mapping[script] = cand
                pool.remove(cand)
                break

    # 2) 相似度兜底
    pairs = []
    for script in scripts:
        if script in mapping:
            continue
        stem = script[:-3]
        for fname in pool:
            score = difflib.SequenceMatcher(None, stem, stem_of(fname)).ratio()
            if score >= 0.6:
                pairs.append((score, script, fname))
    for _, script, fname in sorted(pairs, key=lambda x: -x[0]):
        if script not in mapping and fname in pool:
            mapping[script] = fname
            pool.remove(fname)
    return mapping


def _task_manifest_entry(t):
    """把清单/日志任务统一补齐为前端渲染所需的完整字段。"""
    return {
        'step': t.get('step'),
        'name': t.get('name'),
        'task_name': t.get('task_name'),
        'phase': t.get('phase'),
        'status': t.get('status', 'pending'),
        'start': t.get('start'),
        'end': t.get('end'),
        'duration': t.get('duration'),
        'retry': t.get('retry'),
        'retry_max': t.get('retry_max'),
        'detail_log': t.get('detail_log'),
    }


def _summary_of(tasks):
    """统计各状态任务数（含待运行 pending / 重试中 retrying / 已中断 aborted）。"""
    return {
        'total': len(tasks),
        'success': sum(1 for t in tasks if t['status'] == 'success'),
        'failed': sum(1 for t in tasks if t['status'] == 'failed'),
        'running': sum(1 for t in tasks if t['status'] == 'running'),
        'retrying': sum(1 for t in tasks if t['status'] == 'retrying'),
        'aborted': sum(1 for t in tasks if t['status'] == 'aborted'),
        'pending': sum(1 for t in tasks if t['status'] == 'pending'),
    }


# ---------------------------------------------------------------------------
# 运行状态标记：判断编排脚本是否真的还在跑
# ---------------------------------------------------------------------------

def read_run_pid():
    """读取编排脚本写入的 pid 文件，返回 (pid, run_id)；不可用时返回 (None, '')。"""
    try:
        with open(RUN_PID_FILE, encoding='utf-8') as f:
            lines = [x.strip() for x in f if x.strip()]
    except OSError:
        return None, ''
    if not lines:
        return None, ''
    try:
        pid = int(lines[0])
    except ValueError:
        return None, ''
    return pid, (lines[1] if len(lines) > 1 else '')


def _run_marked_finished(run_id):
    """本轮是否已写入结束标记（正常结束或中途 exit 失败退出都会写）。"""
    try:
        with open(FINISHED_FILE, encoding='utf-8') as f:
            return f.read().strip() == (run_id or '')
    except OSError:
        return False


def _pid_alive_win(pid):
    """Windows 进程存活探测：OpenProcess + GetExitCodeProcess。

    不能用 os.kill(pid, 0)：Windows 上除 CTRL_C_EVENT / CTRL_BREAK_EVENT 外，
    os.kill 一律走 TerminateProcess，0 号"信号"会把目标进程直接杀掉
    （每日任务跑到第 34 步自检时就会把自己杀掉）。
    打不开句柄时用错误码区分：拒绝访问说明进程存在（如 SYSTEM 进程），
    ERROR_INVALID_PARAMETER 说明 pid 不存在。
    """
    import ctypes
    from ctypes import wintypes

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    STILL_ACTIVE = 259
    ERROR_ACCESS_DENIED = 5

    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ctypes.get_last_error() == ERROR_ACCESS_DENIED
    try:
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return code.value == STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def _pid_alive(pid):
    """pid 对应进程是否仍存活（Unix 用 0 号信号探测，Windows 用 OpenProcess 查询）。"""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == 'nt':
        return _pid_alive_win(pid)
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except (OSError, TypeError, ValueError):
        return False


def cron_run_alive(run_id=None, log_mtime=None):
    """编排脚本是否真的还在运行。

    判定顺序：
      1. pid 文件里的 run_id 与当前日志不一致 → 是另一轮的标记，本轮已不在；
      2. 已写入本轮结束标记 → 已退出（正常结束或任务失败 exit）；
      3. 有 pid 文件 → 心跳 2 分钟内刷新且该 pid 仍存活；
      4. 老版本脚本生成的日志没有 pid/心跳 → 退化为「日志 15 分钟内仍有写入」。
    进程被中断（kill/崩溃/关机）后以上条件都会失效，页面因此不会再永久显示“运行中”。
    """
    pid, pid_run_id = read_run_pid()
    if run_id and pid_run_id and pid_run_id != run_id:
        return False
    if _run_marked_finished(run_id):
        return False
    if pid is not None:
        try:
            fresh = (time.time() - os.path.getmtime(HEARTBEAT_FILE)) <= RUN_ALIVE_SECONDS
        except OSError:
            return False
        # 心跳由子 shell 刷新，父进程被 kill -9 时两者会一起消失；
        # 但休眠/挂起会让心跳暂停，再核对 pid 存活可避免把仍在跑的批次误判为已中断
        return fresh and _pid_alive(pid)
    if log_mtime is None:
        return False
    return (time.time() - log_mtime) <= LEGACY_STALE_SECONDS


def alive_run_id():
    """当前确实在运行的批次 run_id；没有存活批次时返回 None。

    供 close_stale_runs 使用：只有真的没有批次在跑时才允许无差别收尾 running 记录。
    """
    _, run_id = read_run_pid()
    if not run_id:
        return None
    return run_id if cron_run_alive(run_id) else None


def cron_run_in_progress():
    """供 /api/cron_run_all 使用：编排脚本是否正在运行（不依赖 Flask 进程内存态）。"""
    return cron_run_alive(read_run_pid()[1] or None)


# 例行任务全量清单缓存（sh 脚本变更需重启 Flask 生效）
_task_manifest_cache = None


def load_task_manifest():
    """计算层：提取全部例行任务清单。

    .py 编排：直接读 STEPS / BATCH_NAMES；
    .sh 编排：依次扫描 log "..." 输出行（批次横幅更新批次，步骤行登记任务）。
    返回按步骤号升序的任务定义列表：
      [{'step': '步骤1/35', 'name': 'xxx.py', 'task_name': 'xxx', 'phase': '第N批任务：...'}]
    """
    global _task_manifest_cache
    if _task_manifest_cache is not None:
        return _task_manifest_cache

    manifest = []
    if _daily_is_py():
        meta = _load_py_meta()
        total = len(meta['steps'])
        for s in meta['steps']:
            if len(s) < 3:
                continue
            batch = s[4] if len(s) > 4 else 0
            batch_vals = meta['batches'].get(batch) or ('', '')
            manifest.append({
                'step': '步骤%s/%s' % (s[0], total),
                'name': s[2],
                'task_name': s[1],
                'phase': batch_vals[-1] if batch_vals else '',
            })
        manifest.sort(key=lambda t: int(re.search(r'(\d+)', str(t['step'])).group(1)))
        _task_manifest_cache = manifest
        return manifest

    phase = ''
    try:
        with open(DAILY_SH_PATH, encoding='utf-8') as f:
            for line in f:
                stripped = line.strip()
                # 只关心 log "..." 输出行，取出引号内正文
                mlog = re.match(r'^log\s+"(.+)"\s*$', stripped)
                if not mlog:
                    continue
                body = mlog.group(1).strip()

                mb = _BATCH_MARK.search(body)
                if mb:
                    phase = mb.group('name').strip()
                    continue
                ms = _CRON_START.match(body)
                if ms:
                    manifest.append({
                        'step': ms.group('step'),
                        'name': ms.group('script'),
                        'task_name': ms.group('task_name').strip(),
                        'phase': phase,
                    })
    except OSError:
        pass

    def _step_key(t):
        m = re.search(r'(\d+)', t['step'] or '')
        return int(m.group(1)) if m else 999

    manifest.sort(key=_step_key)
    _task_manifest_cache = manifest
    return manifest


def _manifest_only_result(manifest, log_dir_exists):
    """无运行日志时返回全量任务清单（状态全部为待运行）。"""
    tasks = [_task_manifest_entry({**t, 'status': 'pending'}) for t in manifest]
    return {
        'log_dir_exists': log_dir_exists,
        'has_run': False,
        'run_id': '',
        'run_date': '',
        'run_time': '',
        'is_today': False,
        'log_file': None,
        'batch_start': None,
        'batch_end': None,
        'batch_duration': None,
        'batch_status': 'unknown',
        'tasks': tasks,
        'summary': _summary_of(tasks),
    }


def parse_cron_run():
    """解析 cron_logs 中最近一次 daily_stock_*.log 编排日志。

    以编排脚本（run_daily_stock_tasks.py，缺失时回退 .sh）的全量任务清单为骨架：日志中出现过的
    任务填充运行状态/时间，未出现的任务状态为 pending（待运行），
    保证页面初始化即展示所有例行任务。

    返回 None 表示 sh 脚本与 cron_logs 目录均不存在；
    返回 {'has_run': False, ...} 表示无运行日志（tasks 仍为全量清单）。
    每次调用都重新读文件，便于页面轮询"运行中"的任务。
    """
    manifest = load_task_manifest()

    if not manifest and not os.path.isdir(CRON_LOG_DIR):
        return None

    if not os.path.isdir(CRON_LOG_DIR):
        return _manifest_only_result(manifest, log_dir_exists=False)

    # 只认本轮运行的正式日志：daily_stock_YYYYMMDD_HHMMSS.log
    # 必须排除 daily_stock_skipped_YYYYMMDD.log（跳过记录），否则按文件名排序时
    # 's' > 数字，跳过日志会永远排在最后并被当成主日志，导致 run_id 为空、33 步全显示待运行
    _MAIN_LOG_RE = re.compile(r'^daily_stock_\d{8}_\d{6}\.log$')
    mains = sorted(p for p in glob.glob(os.path.join(CRON_LOG_DIR, 'daily_stock_*.log'))
                   if _MAIN_LOG_RE.match(os.path.basename(p)))
    if not mains:
        return _manifest_only_result(manifest, log_dir_exists=True)

    path = mains[-1]
    fname = os.path.basename(path)
    m = re.match(r'daily_stock_(\d{4})(\d{2})(\d{2})_(\d{6})\.log$', fname)
    run_id = m.group(0).replace('daily_stock_', '').replace('.log', '') if m else ''
    run_date = f'{m.group(1)}-{m.group(2)}-{m.group(3)}' if m else ''
    run_time = f'{m.group(4)[0:2]}:{m.group(4)[2:4]}:{m.group(4)[4:6]}' if m else ''

    tasks = []
    pending = {}
    pending_script = {}
    phase = ''
    batch_start = batch_end = None
    batch_failed = False

    with open(path, encoding='utf-8', errors='replace') as f:
        for raw in f:
            line = raw.rstrip('\n')
            mm = _CRON_TS_LINE.match(line)
            if not mm:
                continue
            ts, body = mm.group('ts'), mm.group('body').strip()

            # 批次横幅：========== 第N批任务：名称 ==========（名称直接取自日志）
            mb = _BATCH_MARK.search(body)
            if mb:
                phase = mb.group('name').strip()
                continue
            # 批次切换行不带名称（第N批任务完成，开始第M批任务），名称从 shell 脚本映射取
            mt = _BATCH_TRANSITION.search(body)
            if mt:
                phase = _batch_name(mt.group('next')) or f'第{mt.group("next")}批任务'
                continue
            if body == '开始执行每日股票分析任务':
                batch_start = ts
                continue
            if '所有任务执行完成' in body:
                batch_end = ts
                continue

            ms = _CRON_START.match(body)
            if ms:
                idx = len(tasks)
                tasks.append({
                    'step': ms.group('step'),
                    'name': ms.group('script'),
                    'task_name': ms.group('task_name').strip(),
                    'phase': phase,
                    'status': 'running',
                    'start': ts,
                    'end': None,
                    'duration': None,
                    'retry': None,
                })
                pending[(ms.group('step'), ms.group('script'))] = idx
                pending_script[ms.group('script')] = idx
                continue

            me = _CRON_END.match(body)
            if me:
                idx = pending.pop((me.group('step'), me.group('script')), None)
                pending_script.pop(me.group('script'), None)
                if idx is None:
                    continue
                ok = me.group('result') == '成功'
                if not ok:
                    batch_failed = True
                start_dt = datetime.strptime(tasks[idx]['start'], '%Y-%m-%d %H:%M:%S')
                end_dt = datetime.strptime(ts, '%Y-%m-%d %H:%M:%S')
                tasks[idx].update(
                    status='success' if ok else 'failed',
                    end=ts,
                    duration=round((end_dt - start_dt).total_seconds(), 1),
                )
                continue

            # 失败自动重试：任务仍在执行中，标为“重试中”而不是一直显示“运行中”
            mr = _CRON_RETRY.match(body)
            if mr:
                idx = pending_script.get(mr.group('script'))
                if idx is not None:
                    tasks[idx].update(status='retrying',
                                      retry=int(mr.group('num')),
                                      retry_max=(int(mr.group('max'))
                                                 if mr.group('max') else None))
                continue

    detail_logs = _match_detail_logs([t['name'] for t in tasks], run_id)
    for t in tasks:
        t['detail_log'] = detail_logs.get(t['name'])

    # 以清单为骨架合并：清单任务按脚本名匹配日志结果，未出现的补 pending（待运行）
    by_script = {}
    for i, t in enumerate(tasks):
        by_script.setdefault(t['name'], i)
    merged = []
    for mt in manifest:
        i = by_script.pop(mt['name'], None)
        if i is None:
            merged.append(_task_manifest_entry({**mt, 'status': 'pending'}))
        else:
            # 步骤号/任务名/所属批次以 sh 清单为准，与页面清单保持一致
            tasks[i].update(step=mt['step'], task_name=mt['task_name'], phase=mt['phase'])
            merged.append(_task_manifest_entry(tasks[i]))
    # 日志中有但清单没有的任务（sh 改版前的历史日志）追加在末尾，避免信息丢失
    for i in by_script.values():
        merged.append(_task_manifest_entry(tasks[i]))
    tasks = merged

    # 是否真的还在跑：没有结束行不等于仍在执行，需心跳/进程标记佐证
    try:
        log_mtime = os.path.getmtime(path)
    except OSError:
        log_mtime = None
    run_alive = cron_run_alive(run_id, log_mtime)

    if batch_end:
        batch_status = 'failed' if batch_failed else 'success'
    elif batch_failed:
        batch_status = 'failed'
    elif batch_start:
        batch_status = 'running' if run_alive else 'aborted'
    else:
        batch_status = 'unknown'

    if batch_status == 'aborted':
        # 编排进程已不在：仍停在 running/retrying 的任务实际是被中断，不能显示为运行中
        for t in tasks:
            if t['status'] in ('running', 'retrying'):
                t['status'] = 'aborted'

    batch_duration = None
    if batch_start and batch_end:
        batch_duration = round((
            datetime.strptime(batch_end, '%Y-%m-%d %H:%M:%S')
            - datetime.strptime(batch_start, '%Y-%m-%d %H:%M:%S')
        ).total_seconds(), 1)

    return {
        'has_run': True,
        'run_id': run_id,
        'run_date': run_date,
        'run_time': run_time,
        'is_today': run_date == datetime.now().strftime('%Y-%m-%d'),
        'log_file': fname,
        'batch_start': batch_start,
        'batch_end': batch_end,
        'batch_duration': batch_duration,
        'batch_status': batch_status,
        'tasks': tasks,
        'summary': _summary_of(tasks),
    }


# ---------------------------------------------------------------------------
# 三、数据库写入：将解析结果持久化到 task_run_log_t
# ---------------------------------------------------------------------------

def write_run_log(data=None):
    """将解析结果写入 task_run_log_t 表。

    参数：
      data: parse_cron_run() 的返回值。为 None 时自动调用 parse_cron_run()。

    写入策略：
      - 使用 INSERT ... ON DUPLICATE KEY UPDATE（唯一键 uk_run_script = run_id + script_name）
      - 运行中的任务也会写入（status=running），下次轮询时 UPDATE 为最终状态
    """
    if data is None:
        data = parse_cron_run()
    if not data or not data.get('has_run') or not data.get('tasks'):
        return 0

    from module_mysql_connection import get_mysql_connection, close_connection

    run_id = data['run_id']
    run_date = data['run_date']
    batch_status = data.get('batch_status')
    batch_start = data.get('batch_start')
    batch_end = data.get('batch_end')
    batch_duration = data.get('batch_duration')
    summary = data.get('summary', {})
    total = summary.get('total')
    success = summary.get('success')
    failed = summary.get('failed')

    sql = """
        INSERT INTO task_run_log_t
            (source, run_id, run_date, batch_phase, step, script_name, task_name, status,
             start_time, end_time, duration_sec, detail_log,
             batch_status, batch_start, batch_end, batch_duration_sec,
             total_tasks, success_tasks, failed_tasks)
        VALUES ('cron', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s, %s, %s)
        ON DUPLICATE KEY UPDATE
            source='cron',
            task_name=VALUES(task_name), batch_phase=VALUES(batch_phase),
            status=VALUES(status), start_time=VALUES(start_time),
            end_time=VALUES(end_time), duration_sec=VALUES(duration_sec),
            detail_log=VALUES(detail_log), batch_status=VALUES(batch_status),
            batch_start=VALUES(batch_start), batch_end=VALUES(batch_end),
            batch_duration_sec=VALUES(batch_duration_sec),
            total_tasks=VALUES(total_tasks), success_tasks=VALUES(success_tasks),
            failed_tasks=VALUES(failed_tasks)
    """

    conn = get_mysql_connection()
    if not conn:
        return 0
    rows_written = 0
    try:
        with conn.cursor() as cursor:
            for t in data['tasks']:
                if t.get('status') == 'pending':
                    continue   # 待运行任务未实际执行，不写入运行记录表
                cursor.execute(sql, (
                    run_id, run_date,
                    t.get('phase'), t.get('step'), t['name'], t.get('task_name'),
                    t['status'],
                    t.get('start'), t.get('end'), t.get('duration'), t.get('detail_log'),
                    batch_status, batch_start, batch_end, batch_duration,
                    total, success, failed,
                ))
                rows_written += cursor.rowcount
        conn.commit()
    finally:
        close_connection(conn)
    return rows_written


def write_manual_run_log(script, status, start, end, duration, rc=None, log=None,
                         task_name=None, source='manual', biz_date=None, run_id=None):
    """将手动执行的任务记录写入 task_run_log_t 表。

    参数：
      script:    脚本名（如 'update_stock_daily.py'）
      status:    'running' | 'success' | 'failed'
      start:     开始时间字符串 'YYYY-MM-DD HH:MM:SS'
      end:       结束时间字符串（可 None）
      duration:  耗时秒（可 None）
      rc:        退出码（可 None）
      log:       手动日志文件名（可 None）
      task_name: 任务名称（如 '指数日交易数据'，可 None 时从 shell 脚本提取）
      source:    任务来源：'manual'（例行任务监控页手动触发，默认）、
                 'strategy'（策略选股结果页运行选股策略）或
                 'analyzer'（智能分析页提交个股分析）
      biz_date:  业务目标日 'YYYYMMDD'（选股策略提交的目标交易日，可 None）
      run_id:    显式运行编号（可 None）。例行手动触发用
                 'manual_<YYYYMMDD>_<script_stem>'（同日同脚本覆盖更新）；
                 选股策略每次提交独立编号
                 'strategy_<YYYYMMDD_HHMMSS>_<script_stem>'（由调用方生成并透传，
                 保证 running→success 两次写入命中同一行）；
                 智能分析每次提交独立编号
                 'analyzer_<YYYYMMDD_HHMMSS>_<code6>'（同上，由调用方透传）。

    使用 run_id 区分定时批次（YYYYMMDD_HHMMSS）与手动执行。
    """
    from module_mysql_connection import get_mysql_connection, close_connection

    now = datetime.now()
    if run_id is None:
        if source == 'strategy':
            run_id = 'strategy_' + now.strftime('%Y%m%d_%H%M%S') + '_' + script[:-3]
        elif source == 'analyzer':
            run_id = 'analyzer_' + now.strftime('%Y%m%d_%H%M%S')
        else:
            run_id = 'manual_' + now.strftime('%Y%m%d') + '_' + script[:-3]
    run_date = now.strftime('%Y-%m-%d')

    # 若未传入 task_name，尝试从 shell 脚本注释中提取
    if not task_name:
        task_name = _lookup_task_name(script)

    sql = """
        INSERT INTO task_run_log_t
            (source, biz_date, run_id, run_date, batch_phase, step, script_name,
             task_name, status,
             start_time, end_time, duration_sec, detail_log,
             batch_status, batch_start, batch_end, batch_duration_sec,
             total_tasks, success_tasks, failed_tasks)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s, %s, %s)
        ON DUPLICATE KEY UPDATE
            source=VALUES(source), biz_date=VALUES(biz_date),
            task_name=VALUES(task_name), batch_phase=VALUES(batch_phase),
            status=VALUES(status), start_time=VALUES(start_time),
            end_time=VALUES(end_time), duration_sec=VALUES(duration_sec),
            detail_log=VALUES(detail_log), batch_status=VALUES(batch_status),
            batch_start=VALUES(batch_start), batch_end=VALUES(batch_end),
            batch_duration_sec=VALUES(batch_duration_sec),
            total_tasks=VALUES(total_tasks), success_tasks=VALUES(success_tasks),
            failed_tasks=VALUES(failed_tasks)
    """
    phase = {'strategy': '选股策略手动执行',
             'analyzer': '智能分析手动执行'}.get(source, '手动执行')
    batch_status = 'success' if status == 'success' else ('failed' if status == 'failed' else 'running')
    conn = get_mysql_connection()
    if not conn:
        return 0
    try:
        with conn.cursor() as cursor:
            cursor.execute(sql, (
                source, biz_date,
                run_id, run_date,
                phase, '-', script, task_name, status,
                start, end, duration, log,
                batch_status, start, end, duration,
                1,
                1 if status == 'success' else 0,
                1 if status == 'failed' else 0,
            ))
            conn.commit()
            return cursor.rowcount
    except Exception:
        return 0
    finally:
        close_connection(conn)


# ---------------------------------------------------------------------------
# 四、旧批次收尾：把已无对应进程、却仍停留在 running 的历史批次置为中断
# ---------------------------------------------------------------------------

def close_stale_runs(active_run_id=None):
    """把 task_run_log_t 中已结束/已中断、batch_status 仍为 running 的批次收尾。

    参数：
      active_run_id: 当前确实仍在运行的批次编号，传 None 表示没有存活批次。

    编排进程被中断（kill/崩溃/关机）时不会写结束记录，若不收尾，
    这些行会永久停留在 running，与页面/真实状态不一致。返回更新行数。
    """
    from module_mysql_connection import get_mysql_connection, close_connection

    conn = get_mysql_connection()
    if not conn:
        return 0
    try:
        sql = ("UPDATE task_run_log_t "
               "SET batch_status='aborted', "
               "    status=CASE WHEN status IN ('running','retrying') THEN 'aborted' ELSE status END "
               "WHERE source='cron' AND batch_status='running'")
        args = []
        if active_run_id:
            sql += " AND run_id <> %s"
            args.append(active_run_id)
        with conn.cursor() as cur:
            cur.execute(sql, args)
            n = cur.rowcount
        conn.commit()
        return n
    except Exception:
        return 0
    finally:
        close_connection(conn)


# ---------------------------------------------------------------------------
# 五、滚动清理：task_run_log_t 只保留最近 KEEP_TRADE_DAYS 个交易日的数据
# ---------------------------------------------------------------------------

def prune_old_run_logs(keep_days=KEEP_TRADE_DAYS):
    """滚动清理 task_run_log_t：只保留最近 keep_days 个交易日的运行记录。

    交易日以 stock_daily_t 的交易日历为准（cutoff = 倒数第 keep_days 个交易日），
    删除 run_date 早于 cutoff 的记录，即每天滚动删除更早交易日的数据。
    不做清理的情况：stock_daily_t 暂无行情数据（避免误删全部记录）。
    running/pending 状态的记录不删除，避免误删仍在运行的任务。
    返回 (删除行数, 截止交易日)；数据库连接失败返回 (None, None)。
    """
    from module_mysql_connection import get_mysql_connection, close_connection

    conn = get_mysql_connection()
    if not conn:
        return None, None
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT DISTINCT trade_date FROM stock_daily_t "
                "ORDER BY trade_date DESC LIMIT %s", (keep_days,))
            trade_dates = [r['trade_date'] for r in cursor.fetchall()]
            if not trade_dates:
                return 0, None
            d = trade_dates[-1]            # 第 keep_days 个最近的交易日
            cutoff = f'{d[:4]}-{d[4:6]}-{d[6:8]}'
            cursor.execute(
                "DELETE FROM task_run_log_t "
                "WHERE run_date < %s AND status NOT IN ('running', 'pending')",
                (cutoff,))
            deleted = cursor.rowcount
        conn.commit()
        return deleted, cutoff
    finally:
        close_connection(conn)


# ---------------------------------------------------------------------------
# 六、独立运行入口
# ---------------------------------------------------------------------------

if __name__ == '__main__':
    print("=" * 60)
    print("📋 定时任务运行监控 → 写入 task_run_log_t")
    print("=" * 60)

    result = parse_cron_run()
    if not result:
        print("❌ cron_logs 目录不存在")
        sys.exit(1)
    if not result.get('has_run'):
        print("❌ 未找到运行日志（daily_stock_*.log）")
        sys.exit(1)

    print(f"📅 运行编号: {result['run_id']}")
    print(f"📊 批次状态: {result['batch_status']}")
    print(f"📝 任务数: {result['summary']['total']}"
          f"（成功 {result['summary']['success']}, 失败 {result['summary']['failed']}）")

    n = write_run_log(result)
    print(f"✅ 已写入 task_run_log_t: {n} 条记录")

    # 滚动清理：只保留最近 KEEP_TRADE_DAYS 个交易日的运行记录，删除更早交易日的数据
    pruned, cutoff = prune_old_run_logs()
    if pruned is None:
        print("⚠️ 运行记录滚动清理跳过：数据库连接失败")
    elif pruned:
        print(f"🧹 滚动清理：删除 {cutoff} 之前的运行记录 {pruned} 条"
              f"（仅保留最近 {KEEP_TRADE_DAYS} 个交易日）")
    else:
        print(f"🧹 滚动清理：无需删除（表中仅保留最近 {KEEP_TRADE_DAYS} 个交易日）")

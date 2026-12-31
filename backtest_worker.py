#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""回测任务子进程入口 (backtest_worker.py)

由 app.py 在提交回测任务时以子进程方式启动，独立完成
「扫描策略选股 → 计算回测指标 → 结果落库」。

为什么要独立进程：扫描是纯 CPU 计算的 Python 循环，放在 Flask 进程内会与
Web 请求争抢 GIL —— 实测同一个接口空闲时 0.14s、回测扫描时被拖到 20s 以上。
放到子进程后 Web 服务不再受计算任务影响。

进程间约定：
  - 任务状态/进度全程写入 backtest_task_t（前端轮询读库），子进程退出即代表本次执行结束
  - 停止信号：父进程写入 --stop-file 指定的文件，本脚本在每个交易日扫描间隙检查
  - 父进程看护：父进程（Flask）退出后本进程自动退出，避免遗留孤儿进程；
    残留的 running 记录由 app.py 启动回收统一标记为失败

用法（由 app.py 调用，一般不手动执行）：
  python backtest_worker.py --task-id bt_xxx --strategy 2浪日线选股 \
      --start 20160105 --end 20261230 --parent-pid 12345 \
      --stop-file /tmp/myfirstqt_bt_stop/bt_xxx.stop
"""

import argparse
import os
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)


def _pid_alive_win(pid):
    """Windows 进程存活探测：OpenProcess + GetExitCodeProcess。

    不能用 os.kill(pid, 0)：Windows 上除 CTRL_C/CTRL_BREAK 外 os.kill 走
    TerminateProcess，0 号信号会把目标进程直接杀掉。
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


def pid_alive(pid):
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
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def parse_args():
    parser = argparse.ArgumentParser(description='回测任务子进程')
    parser.add_argument('--task-id', required=True, help='任务ID（backtest_task_t 主键）')
    parser.add_argument('--strategy', required=True, help='策略名称')
    parser.add_argument('--start', required=True, help='回测起始日期 YYYYMMDD')
    parser.add_argument('--end', required=True, help='回测结束日期 YYYYMMDD')
    parser.add_argument('--strategy-file', default=None, help='策略 py 文件名')
    parser.add_argument('--parent-pid', type=int, default=0,
                        help='父进程 PID，父进程退出后本进程自动退出')
    parser.add_argument('--stop-file', default=None,
                        help='停止标记文件路径，文件出现即中止扫描')
    return parser.parse_args()


def main():
    args = parse_args()

    from backtest_scanner import scan_strategy
    from backtest_backend import (run_backtest, save_backtest_result,
                                  update_backtest_task_progress,
                                  set_backtest_task_stage, finish_backtest_task)

    def _should_stop():
        """停止条件：停止标记文件存在，或父进程（Flask）已退出。"""
        if args.stop_file and os.path.exists(args.stop_file):
            return True
        if args.parent_pid and not pid_alive(args.parent_pid):
            return True
        return False

    def _progress_cb(done, total, current_date):
        update_backtest_task_progress(args.task_id, done, total, current_date, 'scanning')
        # 返回 True 通知扫描器中止
        return _should_stop()

    try:
        # 1. 扫描策略选股记录（errors 收集策略加载/执行异常，避免静默当成「0 只」）
        scan_errors = []
        scan_result = scan_strategy(args.strategy, args.start, args.end,
                                    progress_cb=_progress_cb, errors=scan_errors)
        if isinstance(scan_result, dict) and scan_result.get('cancelled'):
            finish_backtest_task(args.task_id, 'stopped', error='任务已停止')
            return 0
        if isinstance(scan_result, dict) and scan_result.get('error'):
            raise RuntimeError(scan_result['error'])
        if scan_errors:
            first = scan_errors[0]
            msg = ('策略分析失败 %d 次，首个错误（%s / %s）：%s'
                   % (len(scan_errors), first.get('trade_date'),
                      first.get('strategy'), first.get('error')))
            if not scan_result:
                # 全区间没有任何成功分析：判为失败，避免前端显示「回测完成、0 只」
                raise RuntimeError(msg)
            print('⚠️ ' + msg + '（其余日期仍有选股结果，继续计算）')

        # 扫描结束到开始计算之间也响应停止
        if _should_stop():
            finish_backtest_task(args.task_id, 'stopped', error='任务已停止')
            return 0

        # 2. 计算回测指标
        set_backtest_task_stage(args.task_id, 'computing')
        result = run_backtest(args.strategy, args.start, args.end, records=scan_result)
        if result.get('error'):
            raise RuntimeError(result['error'])

        # 3. 有明细数据时持久化到 strategy_backtest_result_t
        saved = False
        save_error = ''
        if result.get('detail'):
            save_info = save_backtest_result(result, args.strategy_file)
            saved = bool(save_info.get('ok', False))
            if not saved:
                save_error = save_info.get('error', '')
        result['strategy_file'] = args.strategy_file
        result['saved'] = saved
        if scan_errors:
            result['analyze_errors'] = len(scan_errors)
        if save_error:
            result['save_error'] = save_error

        finish_backtest_task(args.task_id, 'done', saved=saved)
        return 0
    except Exception as e:
        finish_backtest_task(args.task_id, 'failed', error=str(e))
        return 1


if __name__ == '__main__':
    sys.exit(main())

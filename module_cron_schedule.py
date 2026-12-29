#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""跨平台定时任务调度器：统一读取/修改例行任务的执行时间。

支持平台：
  - macOS   : launchd plist（~/Library/LaunchAgents/com.luckboy.dailystocktasks.plist）
  - Linux   : crontab（当前用户）
  - Windows : schtasks 计划任务（myFirstQT-daily）

统一接口：
  read_schedule()  -> dict(hour, minute, weekdays, label, platform)
  write_schedule(hour, minute) -> (reload_ok, platform)
"""

import os
import re
import subprocess
import sys

# 例行任务在各平台的标识
MACOS_PLIST = os.path.expanduser('~/Library/LaunchAgents/com.luckboy.dailystocktasks.plist')
LINUX_CRON_MARKER = 'run_daily_stock_tasks'   # 同时匹配 .py / .sh 编排脚本
WINDOWS_TASK_NAME = 'myFirstQT-daily'


def get_platform():
    """返回当前平台标识：macos / linux / windows / other。"""
    if sys.platform == 'darwin':
        return 'macos'
    if sys.platform.startswith('linux'):
        return 'linux'
    if sys.platform in ('win32', 'cygwin', 'msys'):
        return 'windows'
    return 'other'


# ---------------------------------------------------------------- macOS

def _macos_read():
    import plistlib
    if not os.path.exists(MACOS_PLIST):
        raise FileNotFoundError('未找到 launchd 定时任务配置：' + MACOS_PLIST)
    with open(MACOS_PLIST, 'rb') as f:
        data = plistlib.load(f)
    entries = data.get('StartCalendarInterval') or []
    if isinstance(entries, dict):
        entries = [entries]
    if not entries:
        raise ValueError('launchd 配置缺少 StartCalendarInterval')
    e = entries[0]
    return {
        'hour': int(e.get('Hour', 0)),
        'minute': int(e.get('Minute', 0)),
        'weekdays': [int(x.get('Weekday')) for x in entries if x.get('Weekday') is not None],
        'label': data.get('Label') or 'com.luckboy.dailystocktasks',
    }


def _macos_write(hour, minute):
    import plistlib
    with open(MACOS_PLIST, 'rb') as f:
        data = plistlib.load(f)
    entries = data.get('StartCalendarInterval') or []
    if isinstance(entries, dict):
        entries = [entries]
    for e in entries:
        e['Hour'] = hour
        e['Minute'] = minute
    data['StartCalendarInterval'] = entries
    tmp = MACOS_PLIST + '.tmp'
    with open(tmp, 'wb') as f:
        plistlib.dump(data, f)
    os.replace(tmp, MACOS_PLIST)
    # 重载 launchd 任务，让新时间立即生效（unload 失败可忽略：可能原本未加载）
    try:
        subprocess.run(['launchctl', 'unload', MACOS_PLIST],
                       capture_output=True, timeout=10)
        r = subprocess.run(['launchctl', 'load', MACOS_PLIST],
                           capture_output=True, timeout=10)
        return r.returncode == 0
    except Exception:
        return False


# ---------------------------------------------------------------- Linux

def _linux_read_crontab():
    """读取当前用户 crontab 文本，不存在时返回空字符串。"""
    r = subprocess.run(['crontab', '-l'], capture_output=True, text=True, timeout=10)
    if r.returncode != 0:
        return ''
    return r.stdout


def _linux_read():
    text = _linux_read_crontab()
    for line in text.splitlines():
        stripped = line.strip()
        if LINUX_CRON_MARKER in stripped and not stripped.startswith('#'):
            # cron 格式: 分 时 日 月 周 命令（前 5 字段为调度表达式）
            m = re.match(r'(\d+)\s+(\d+)\s+(\S+)\s+(\S+)\s+(\S+)\s+', stripped)
            if m:
                return {
                    'minute': int(m.group(1)),
                    'hour': int(m.group(2)),
                    'weekdays': [1, 2, 3, 4, 5],  # 部署脚本固定周一至周五
                    'label': 'crontab（当前用户）',
                }
    raise FileNotFoundError(
        'crontab 中未找到例行任务条目（包含 %s 的行）' % LINUX_CRON_MARKER)


def _linux_write(hour, minute):
    text = _linux_read_crontab()
    lines = text.splitlines()
    new_lines = []
    found = False
    for line in lines:
        stripped = line.strip()
        if LINUX_CRON_MARKER in stripped and not stripped.startswith('#'):
            m = re.match(r'(\s*)(\d+)\s+(\d+)\s+(.*)', line)
            if m:
                # 保留前导空白 + 新分钟 + 新小时 + 其余部分（日月周与命令）
                new_lines.append('%s%d %d %s' % (m.group(1), minute, hour, m.group(4)))
                found = True
                continue
        new_lines.append(line)
    if not found:
        raise FileNotFoundError(
            'crontab 中未找到例行任务条目（包含 %s 的行）' % LINUX_CRON_MARKER)
    new_cron = '\n'.join(new_lines) + '\n'
    p = subprocess.run(['crontab', '-'], input=new_cron,
                       capture_output=True, text=True, timeout=10)
    return p.returncode == 0


# ---------------------------------------------------------------- Windows

def _windows_decode(raw):
    """schtasks /XML 在 Windows 上输出 UTF-16 LE，这里做容错解码。"""
    for enc in ('utf-16', 'utf-8', 'gbk', 'latin-1'):
        try:
            text = raw.decode(enc)
            if 'StartBoundary' in text:
                return text
        except Exception:
            continue
    return raw.decode('utf-8', errors='ignore')


def _windows_read():
    r = subprocess.run(['schtasks', '/Query', '/TN', WINDOWS_TASK_NAME, '/XML'],
                       capture_output=True, timeout=15)
    if r.returncode != 0:
        raise FileNotFoundError('未找到计划任务：' + WINDOWS_TASK_NAME)
    text = _windows_decode(r.stdout)
    # <StartBoundary>2024-01-01T17:00:00</StartBoundary>
    m = re.search(r'T(\d{2}):(\d{2})', text)
    if m:
        return {
            'hour': int(m.group(1)),
            'minute': int(m.group(2)),
            'weekdays': [1, 2, 3, 4, 5],
            'label': WINDOWS_TASK_NAME,
        }
    raise ValueError('无法从计划任务 XML 解析出执行时间')


def _windows_write(hour, minute):
    st = '%02d:%02d' % (hour, minute)
    r = subprocess.run(['schtasks', '/Change', '/TN', WINDOWS_TASK_NAME, '/ST', st],
                       capture_output=True, timeout=15)
    return r.returncode == 0


# ---------------------------------------------------------------- 统一接口

def read_schedule():
    """读取当前定时任务配置。

    返回 dict：hour, minute, weekdays, label, platform
    读取失败抛出异常（FileNotFoundError / ValueError / RuntimeError）。
    """
    platform = get_platform()
    if platform == 'macos':
        info = _macos_read()
    elif platform == 'linux':
        info = _linux_read()
    elif platform == 'windows':
        info = _windows_read()
    else:
        raise RuntimeError('不支持的操作系统：' + sys.platform)
    info['platform'] = platform
    return info


def write_schedule(hour, minute):
    """修改定时任务执行时间。

    返回 (reload_ok, platform)；reload_ok 表示重载/写入是否成功。
    """
    platform = get_platform()
    if platform == 'macos':
        ok = _macos_write(hour, minute)
    elif platform == 'linux':
        ok = _linux_write(hour, minute)
    elif platform == 'windows':
        ok = _windows_write(hour, minute)
    else:
        raise RuntimeError('不支持的操作系统：' + sys.platform)
    return ok, platform

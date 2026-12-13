#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
删除 N 天前的所有历史分析报告。

分析报告由智能分析（stock_analyzer）生成，以 .html 文件形式落盘在
项目的 pages/stock_analyzer/ 目录下，文件名格式为：
    {股票名称}-{股票代码}-{YYYYMMDD}.html

本脚本仅清理该目录下、文件名日期（或文件修改时间）早于 cutoff 的 .html 文件，
不会触碰其他目录或生成器源码。默认删除 3 天前的报告，可通过 --days 调整。

用法：
    python delete_history_stock_analysis_report_3d_data.py            # 删除 3 天前的报告
    python delete_history_stock_analysis_report_3d_data.py --days 7   # 删除 7 天前的报告
    python delete_history_stock_analysis_report_3d_data.py --dry-run  # 仅预览，不实际删除
"""

import argparse
import os
import re
from datetime import datetime, timedelta


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ANALYZER_DIR = os.path.join(BASE_DIR, 'pages', 'stock_analyzer')

# 文件名日期段：{名称}-{代码}-{YYYYMMDD}.html 中最后的 8 位数字
_DATE_RE = re.compile(r'^\d{8}$')


def _file_date(fpath: str, fname: str):
    """返回报告所属日期（datetime.date）。

    优先从文件名解析业务日期（最后一个 '-' 后的 8 位数字）；
    解析失败时退化为文件修改时间的日期，避免漏删不合规命名的旧报告。
    """
    stem = fname[:-5] if fname.lower().endswith('.html') else fname
    parts = stem.rsplit('-', 2)
    if len(parts) == 3 and _DATE_RE.match(parts[2]):
        try:
            return datetime.strptime(parts[2], '%Y%m%d').date()
        except ValueError:
            pass
    return datetime.fromtimestamp(os.path.getmtime(fpath)).date()


def main():
    parser = argparse.ArgumentParser(
        description='删除 N 天前的历史分析报告（默认 3 天）。')
    parser.add_argument('--days', type=int, default=3,
                        help='保留最近 N 天的报告，删除更早的（默认 3）')
    parser.add_argument('--dry-run', action='store_true',
                        help='仅预览将删除的文件，不实际删除')
    args = parser.parse_args()

    if args.days < 0:
        print('错误：--days 不能为负数')
        return 2

    today = datetime.now().date()
    cutoff = today - timedelta(days=args.days)
    print(f'基准日期: {today}  保留 >= {cutoff} 的报告，删除更早的 (--days={args.days})')

    if not os.path.isdir(ANALYZER_DIR):
        print(f'报告目录不存在: {ANALYZER_DIR}，无需清理')
        return 0

    dir_real = os.path.realpath(ANALYZER_DIR)
    deleted, skipped, failed = [], [], []
    freed = 0

    for fname in sorted(os.listdir(ANALYZER_DIR)):
        if not fname.lower().endswith('.html'):
            continue
        fpath = os.path.join(ANALYZER_DIR, fname)
        if not os.path.isfile(fpath):
            continue
        # 二次校验防路径穿越（确保真实路径仍在报告目录内）
        if not os.path.realpath(fpath).startswith(dir_real + os.sep) \
                and os.path.realpath(fpath) != dir_real:
            skipped.append(fname)
            continue
        try:
            fdate = _file_date(fpath, fname)
        except OSError as e:
            failed.append({'fname': fname, 'error': f'读取失败: {e}'})
            continue
        if fdate < cutoff:
            size = os.path.getsize(fpath)
            if args.dry_run:
                print(f'  [预览] 将删除 {fname}  (日期 {fdate}, {size} 字节)')
                deleted.append(fname)
                freed += size
            else:
                try:
                    os.remove(fpath)
                    print(f'  [已删] {fname}  (日期 {fdate}, {size} 字节)')
                    deleted.append(fname)
                    freed += size
                except OSError as e:
                    failed.append({'fname': fname, 'error': str(e)[:120]})
        else:
            skipped.append(fname)

    print('-' * 50)
    print(f'扫描目录: {ANALYZER_DIR}')
    print(f'模式: {"预览(未实际删除)" if args.dry_run else "实际删除"}')
    print(f'删除: {len(deleted)} 个  保留: {len(skipped)} 个  失败: {len(failed)} 个'
          + (f'  释放空间: {freed / 1024:.1f} KB' if freed else ''))
    if failed:
        for it in failed:
            print(f'  失败: {it}')
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

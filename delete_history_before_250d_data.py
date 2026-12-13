#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
历史数据清理：删除各表中 N 天（默认 250 自然日）之前的行情/指标数据。

覆盖表（日期列）：
  1. etf_daily_t                    trade_date
  2. index_breadth_daily_t          trade_date
  3. index_daily_t                  trade_date
  4. industry_heat_daily_t          trade_date
  5. market_overview_metric_daily_t trade_date
  6. rzrq_ye_t                      trade_date
  7. stock_daily_basic_info_t       trade_date
  8. stock_daily_boll_t             trade_date
  9. stock_daily_factor_t           trade_date
 10. stock_dfcf_industry_t          update_time（该表无 trade_date，按快照写入时间）
 11. stock_daily_t                  trade_date
 12. stock_index_daily_t            trade_date
 13. stock_index_future_daily_t     trade_date
 14. boll_daily_t                   trade_date

用法：
  python3 delete_history_before_250d_data.py                 # 按配置区 KEEP_DAYS 保留最近 N 天
  python3 delete_history_before_250d_data.py --dry-run       # 只统计将要删除的行数
  python3 delete_history_before_250d_data.py --days 400      # 临时覆盖保留天数
  python3 delete_history_before_250d_data.py --batch 20000   # 临时覆盖每批删除行数

说明：
  - 截止日 = 今天 − N 天（自然日），只删除该日之前的记录，当天及之后全部保留
  - 分批 DELETE + 每批提交，避免长事务锁表；单表失败不影响其它表
  - 交易日口径的 trade_date 为 varchar(8) 'YYYYMMDD'，直接字符串比较
"""

import argparse
import os
import sys
import time
from datetime import datetime, timedelta

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from module_mysql_connection import get_mysql_connection, close_connection


# ---------- 配置区（可直接改这里；命令行参数优先级更高） ----------
KEEP_DAYS = 350         # 保留最近多少天（自然日）的数据，更早的删除
DELETE_BATCH = 50000    # 每批删除行数，避免长事务锁表


# (表名, 日期列, 日期列类型) —— kind: 'day'=YYYYMMDD 字符串；'datetime'=timestamp
TABLES = [
    ('etf_daily_t', 'trade_date', 'day'),
    ('index_breadth_daily_t', 'trade_date', 'day'),
    ('index_daily_t', 'trade_date', 'day'),
    ('industry_heat_daily_t', 'trade_date', 'day'),
    ('market_overview_metric_daily_t', 'trade_date', 'day'),
    ('rzrq_ye_t', 'trade_date', 'day'),
    ('stock_daily_basic_info_t', 'trade_date', 'day'),
    ('stock_daily_boll_t', 'trade_date', 'day'),
    ('stock_daily_factor_t', 'trade_date', 'day'),
    ('stock_dfcf_industry_t', 'update_time', 'datetime'),
    ('stock_daily_t', 'trade_date', 'day'),
    ('stock_index_daily_t', 'trade_date', 'day'),
    ('stock_index_future_daily_t', 'trade_date', 'day'),
    ('boll_daily_t', 'trade_date', 'day'),
]


def _cutoff(days: int, kind: str) -> str:
    """早于该值的记录将被删除。"""
    day = (datetime.now() - timedelta(days=days)).strftime('%Y%m%d')
    return day if kind == 'day' else f"{day[:4]}-{day[4:6]}-{day[6:]} 00:00:00"


def _column_exists(cur, table: str, column: str) -> bool:
    cur.execute("""
        SELECT 1 FROM information_schema.COLUMNS
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND COLUMN_NAME = %s
    """, (table, column))
    return cur.fetchone() is not None


def clean_table(conn, table: str, column: str, kind: str,
                cutoff: str, batch: int, dry_run: bool) -> dict:
    """删除单表过期数据，返回统计信息。"""
    stat = {'table': table, 'column': column, 'deleted': 0,
            'skipped': False, 'error': None, 'elapsed': 0.0}
    started = time.time()
    try:
        with conn.cursor() as cur:
            if not _column_exists(cur, table, column):
                stat['skipped'] = True
                stat['error'] = f'缺少列 {column}'
                return stat
            cur.execute(f"SELECT COUNT(*) n FROM `{table}` WHERE `{column}` < %s", (cutoff,))
            total = int(cur.fetchone()['n'])
            stat['to_delete'] = total
            if dry_run or total == 0:
                return stat
            while True:
                cur.execute(f"DELETE FROM `{table}` WHERE `{column}` < %s LIMIT %s",
                            (cutoff, batch))
                n = cur.rowcount
                conn.commit()
                stat['deleted'] += n
                if n < batch:
                    break
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        stat['error'] = str(exc)
    finally:
        stat['elapsed'] = round(time.time() - started, 1)
    return stat


def main():
    parser = argparse.ArgumentParser(description='删除各表 N 天前的历史数据')
    parser.add_argument('--days', type=int, default=KEEP_DAYS,
                        help=f'保留最近多少天（自然日），默认 {KEEP_DAYS}（配置区 KEEP_DAYS）')
    parser.add_argument('--batch', type=int, default=DELETE_BATCH,
                        help=f'每批删除行数，默认 {DELETE_BATCH}（配置区 DELETE_BATCH）')
    parser.add_argument('--dry-run', action='store_true',
                        help='只统计将要删除的行数，不实际删除')
    args = parser.parse_args()
    if args.days <= 0:
        print('❌ --days 必须大于 0')
        sys.exit(1)

    today = datetime.now().strftime('%Y%m%d')
    print('=' * 78)
    print(f"🧹 历史数据清理 {'（演练模式，不删除）' if args.dry_run else ''}")
    print(f"  今天: {today}   保留最近: {args.days} 天   每批: {args.batch} 行")
    print(f"  单表失败不影响其它表；交易日列按 YYYYMMDD 字符串比较")
    print('=' * 78)

    conn = get_mysql_connection()
    if not conn:
        print('❌ 数据库连接失败')
        sys.exit(1)
    results = []
    try:
        for idx, (table, column, kind) in enumerate(TABLES, 1):
            cutoff = _cutoff(args.days, kind)
            print(f"\n[{idx}/{len(TABLES)}] {table}（{column} < {cutoff}）")
            stat = clean_table(conn, table, column, kind, cutoff, args.batch, args.dry_run)
            results.append(stat)
            if stat['skipped'] or stat['error']:
                print(f"  ⚠️ 跳过：{stat['error']}")
            elif stat.get('to_delete', 0) == 0:
                print('  ✅ 无需清理（无更早数据）')
            elif args.dry_run:
                print(f"  拟删除 {stat['to_delete']} 行")
            else:
                print(f"  ✅ 已删除 {stat['deleted']} 行，耗时 {stat['elapsed']}s")
    finally:
        close_connection(conn)

    total = sum(r.get('deleted', 0) for r in results)
    planned = sum(r.get('to_delete', 0) for r in results)
    failed = [r['table'] for r in results if r['error']]
    print('\n' + '=' * 78)
    if args.dry_run:
        print(f"📊 演练完成：共拟删除 {planned} 行")
    else:
        print(f"📊 清理完成：共删除 {total} 行")
    if failed:
        print('⚠️ 以下表未成功处理：' + '、'.join(failed))
    print('=' * 78)


if __name__ == '__main__':
    main()
#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
获取 A 股十大股东 / 十大流通股东数据并写入 stock_top10_sharehold_t。

数据来源（Tushare）:
  - 十大流通股东: https://tushare.pro/document/2?doc_id=62  top10_floatholders
  - 十大股东:     https://tushare.pro/document/2?doc_id=61  top10_holders

两类数据共用 stock_top10_sharehold_t，通过 holder_scope 区分：
  - holder_scope='float'：十大流通股东
  - holder_scope='total'：十大股东

用法:
  python update_stock_sharehold_top10.py                    # 最新报告期，两类股东都拉取
  python update_stock_sharehold_top10.py --scope float      # 仅十大流通股东
  python update_stock_sharehold_top10.py --scope total      # 仅十大股东
  python update_stock_sharehold_top10.py --period 20260630
  python update_stock_sharehold_top10.py --periods 4        # 回补最近 4 个报告期
"""

import argparse
import os
import sys
import time
from datetime import date

import tushare as ts

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from module_mysql_connection import get_mysql_connection, close_connection

TS_TOKEN = '228556619d635e28811329f4ecf6c70ae9ab57cc7a4e4d9b3b540ff3'
# 单页条数：实测接口一次返回 5000~6000 行均为 1.2~1.8 秒，单页开销基本固定，
# 因此把每页从 2000 提到 5000，一个报告期的请求数从 30 次降到 12 次左右
PAGE_SIZE = 5000
MAX_RETRY = 3

SCOPE_FLOAT = 'float'   # 十大流通股东
SCOPE_TOTAL = 'total'   # 十大股东
SCOPE_NAMES = {SCOPE_FLOAT: '十大流通股东', SCOPE_TOTAL: '十大股东'}
API_BY_SCOPE = {SCOPE_FLOAT: 'top10_floatholders', SCOPE_TOTAL: 'top10_holders'}

CREATE_SQL = """
CREATE TABLE IF NOT EXISTS stock_top10_sharehold_t (
    ts_code VARCHAR(12) NOT NULL COMMENT '股票代码',
    ann_date VARCHAR(8) DEFAULT NULL COMMENT '公告日期',
    end_date VARCHAR(8) NOT NULL COMMENT '报告期',
    holder_scope VARCHAR(10) NOT NULL DEFAULT 'float' COMMENT '股东口径: total=十大股东, float=十大流通股东',
    holder_name VARCHAR(200) NOT NULL COMMENT '股东名称',
    hold_amount DECIMAL(20, 4) DEFAULT NULL COMMENT '持有数量(股)',
    hold_ratio DECIMAL(10, 4) DEFAULT NULL COMMENT '占总股本比例(%)',
    hold_float_ratio DECIMAL(10, 4) DEFAULT NULL COMMENT '占流通股本比例(%)',
    hold_change DECIMAL(20, 4) DEFAULT NULL COMMENT '持有数量变动(股)',
    holder_type VARCHAR(50) DEFAULT NULL COMMENT '股东类型',
    update_time TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',
    PRIMARY KEY (ts_code, end_date, holder_scope, holder_name),
    KEY idx_end_date (end_date),
    KEY idx_ts_code (ts_code),
    KEY idx_scope (holder_scope)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='十大股东/十大流通股东';
"""

INSERT_SQL = """
REPLACE INTO stock_top10_sharehold_t (
    ts_code, ann_date, end_date, holder_scope, holder_name, hold_amount,
    hold_ratio, hold_float_ratio, hold_change, holder_type
) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
"""


def latest_period(today=None):
    """返回不晚于今天的最近季度报告期（YYYYMMDD）。"""
    d = today or date.today()
    ymd = d.strftime('%Y%m%d')
    ends = [f'{d.year}0331', f'{d.year}0630', f'{d.year}0930', f'{d.year}1231']
    valid = [p for p in ends if p <= ymd]
    return valid[-1] if valid else f'{d.year - 1}1231'


def recent_periods(n):
    """返回最近 n 个季度报告期（倒序）。"""
    d = date.today()
    periods = []
    year = d.year
    while len(periods) < n:
        for md in ('1231', '0930', '0630', '0331'):
            p = f'{year}{md}'
            if p <= d.strftime('%Y%m%d'):
                periods.append(p)
                if len(periods) >= n:
                    break
        year -= 1
    return periods


def _primary_key_columns(cur):
    cur.execute(
        "SELECT column_name FROM information_schema.statistics "
        "WHERE table_schema=DATABASE() AND table_name='stock_top10_sharehold_t' "
        "AND index_name='PRIMARY' ORDER BY seq_in_index")
    return [str(next(iter(r.values()))).lower() for r in cur.fetchall()]


def ensure_table(conn):
    """建表；老表自动补 holder_scope 列并升级主键（保留已有流通股东数据）。"""
    with conn.cursor() as cur:
        cur.execute(CREATE_SQL)
        cur.execute("SHOW COLUMNS FROM stock_top10_sharehold_t LIKE 'holder_scope'")
        if not cur.fetchone():
            cur.execute(
                "ALTER TABLE stock_top10_sharehold_t ADD COLUMN holder_scope VARCHAR(10) "
                "NOT NULL DEFAULT 'float' COMMENT '股东口径: total=十大股东, float=十大流通股东' "
                "AFTER end_date")
            print("✅ 已新增字段 holder_scope")
        expected = ['ts_code', 'end_date', 'holder_scope', 'holder_name']
        if _primary_key_columns(cur) != expected:
            cur.execute(
                "ALTER TABLE stock_top10_sharehold_t DROP PRIMARY KEY, "
                "ADD PRIMARY KEY (ts_code, end_date, holder_scope, holder_name)")
            print("✅ 已升级主键为 (ts_code, end_date, holder_scope, holder_name)")
        cur.execute("SHOW INDEX FROM stock_top10_sharehold_t WHERE Key_name='idx_scope'")
        if not cur.fetchall():
            cur.execute("ALTER TABLE stock_top10_sharehold_t ADD KEY idx_scope (holder_scope)")
    conn.commit()
    print('✅ 表 stock_top10_sharehold_t 已就绪')


def _num(v):
    try:
        if v is None:
            return None
        f = float(v)
        return None if f != f else f          # NaN -> None
    except (TypeError, ValueError):
        return None


def _text(v):
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def fetch_page(pro, api_name, period, offset, limit):
    last_err = None
    for attempt in range(1, MAX_RETRY + 1):
        try:
            fn = getattr(pro, api_name)
            return fn(period=period, offset=offset, limit=limit)
        except Exception as e:
            last_err = e
            print(f'  重试 {attempt}/{MAX_RETRY} (period={period}, offset={offset}): {e}')
            time.sleep(2 * attempt)
    raise last_err


def sync_period(conn, pro, period, scope, page_size, max_pages=0):
    """分页拉取一个报告期的一类股东并写入，返回写入行数。

    写入按页 executemany（保持内存占用恒定），事务在本口径全部页拉完后统一提交，
    避免每页一次 fsync；中途异常时未提交部分会随连接关闭回滚，重跑用 REPLACE 幂等覆盖。
    """
    api_name = API_BY_SCOPE[scope]
    offset, total, pages = 0, 0, 0
    while True:
        df = fetch_page(pro, api_name, period, offset, page_size)
        if df is None or df.empty:
            break
        rows = []
        # to_dict('records') 比 iterrows 快一个数量级（逐行构造 Series 开销大）
        for r in df.to_dict('records'):
            code = _text(r.get('ts_code'))
            end_date = _text(r.get('end_date')) or period
            holder = _text(r.get('holder_name'))
            if not code or not holder:
                continue
            rows.append((
                code, _text(r.get('ann_date')), end_date, scope, holder,
                _num(r.get('hold_amount')), _num(r.get('hold_ratio')),
                _num(r.get('hold_float_ratio')), _num(r.get('hold_change')),
                _text(r.get('holder_type')),
            ))
        if rows:
            with conn.cursor() as cur:
                cur.executemany(INSERT_SQL, rows)
            total += len(rows)
        pages += 1
        got = len(df)
        offset += got
        print(f'  {SCOPE_NAMES[scope]} period={period} 第 {pages} 页: {got} 条，累计 {total} 条')
        if got < page_size:
            break
        if max_pages and pages >= max_pages:
            print(f'  已达到最大页数限制 {max_pages}，提前结束')
            break
    conn.commit()
    return total, pages


def main():
    parser = argparse.ArgumentParser(description='获取十大股东/十大流通股东并写入 stock_top10_sharehold_t')
    parser.add_argument('--period', help='指定报告期 YYYYMMDD')
    parser.add_argument('--periods', type=int, default=1, help='回补最近 N 个报告期（默认 1）')
    parser.add_argument('--scope', choices=['both', SCOPE_FLOAT, SCOPE_TOTAL],
                        default='both', help='股东口径：both/float/total（默认 both）')
    parser.add_argument('--limit', type=int, default=PAGE_SIZE, help='每页条数（默认 5000）')
    parser.add_argument('--max-pages', type=int, default=0, help='最多拉取页数（0=不限，调试用）')
    args = parser.parse_args()

    periods = [args.period] if args.period else recent_periods(max(1, args.periods))
    scopes = [SCOPE_FLOAT, SCOPE_TOTAL] if args.scope == 'both' else [args.scope]
    print(f'📅 待同步报告期: {", ".join(periods)}')
    print(f'📂 股东口径: {", ".join(SCOPE_NAMES[s] for s in scopes)}')

    conn = get_mysql_connection()
    if not conn:
        print('❌ 数据库连接失败')
        sys.exit(1)

    pro = ts.pro_api(TS_TOKEN)
    try:
        ensure_table(conn)
        grand_total = 0
        for period in periods:
            for scope in scopes:
                print(f'⬇️  拉取 {SCOPE_NAMES[scope]} 报告期 {period} ...')
                total, pages = sync_period(conn, pro, period, scope,
                                           max(1, args.limit), args.max_pages)
                grand_total += total
                print(f'✅ {SCOPE_NAMES[scope]} {period} 完成：{pages} 页 / {total} 条')
        print(f'🎉 全部完成：共写入 {grand_total} 条股东记录')
    finally:
        close_connection(conn)


if __name__ == '__main__':
    main()

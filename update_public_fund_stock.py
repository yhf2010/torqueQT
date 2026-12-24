#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
公募基金持仓数据更新任务 (update_public_fund_stock.py)

数据来源（Tushare）：
  公募基金持仓数据: https://tushare.pro/document/2?doc_id=121  (fund_portfolio)
  公募基金基础信息: https://tushare.pro/document/2?doc_id=19   (fund_basic, market='O')

1. 公募基金基础信息（fund_basic）全量分页拉取后写入 public_fund_basic_t；
2. 持仓明细按报告期 period 分页（offset/limit）拉取后写入 public_fund_stock_t。

两张表均采用 REPLACE INTO 写入，重复执行幂等；
public_fund_stock_t 主键 (fund_code, end_date, symbol)，同一基金同一报告期同一股票的更正数据会覆盖。

用法：
  .venv/bin/python update_public_fund_stock.py                      # 基金列表 + 最近一个已完成报告期持仓
  .venv/bin/python update_public_fund_stock.py --period 20260930    # 指定报告期
  .venv/bin/python update_public_fund_stock.py --periods 4          # 回补最近 4 个报告期
  .venv/bin/python update_public_fund_stock.py --skip-basic         # 只更新持仓，不更新基金基础信息
  .venv/bin/python update_public_fund_stock.py --limit 2000 --max-pages 2   # 调试（限制页数）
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
PAGE_SIZE = 5000          # 单页条数（接口上限 8000）
MAX_RETRY = 3             # 单页请求失败重试次数
API_SLEEP = 0.5           # 相邻分页请求间隔（秒）

CREATE_SQL = """
CREATE TABLE IF NOT EXISTS public_fund_stock_t (
    fund_code       VARCHAR(12)   NOT NULL COMMENT '基金代码(ts_code)',
    end_date        VARCHAR(8)    NOT NULL COMMENT '报告期(截止日期)',
    symbol          VARCHAR(12)   NOT NULL COMMENT '股票代码',
    ann_date        VARCHAR(8)    DEFAULT NULL COMMENT '公告日期',
    mkv             DECIMAL(20,2) DEFAULT NULL COMMENT '持有股票市值(元)',
    amount          DECIMAL(20,2) DEFAULT NULL COMMENT '持有股票数量(股)',
    stk_mkv_ratio   DECIMAL(16,4) DEFAULT NULL COMMENT '占基金股票市值比(%)',
    stk_float_ratio DECIMAL(10,4) DEFAULT NULL COMMENT '占股票流通股本比例(%)',
    update_time     TIMESTAMP     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',
    PRIMARY KEY (fund_code, end_date, symbol),
    KEY idx_end_date (end_date),
    KEY idx_symbol_end (symbol, end_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='公募基金股票持仓明细';
"""

INSERT_SQL = """
REPLACE INTO public_fund_stock_t (
    fund_code, end_date, symbol, ann_date, mkv, amount, stk_mkv_ratio, stk_float_ratio
) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
"""

CREATE_BASIC_SQL = """
CREATE TABLE IF NOT EXISTS public_fund_basic_t (
    ts_code         VARCHAR(12)   NOT NULL COMMENT '基金代码',
    name            VARCHAR(80)   DEFAULT NULL COMMENT '基金简称',
    management      VARCHAR(80)   DEFAULT NULL COMMENT '基金管理人',
    custodian       VARCHAR(80)   DEFAULT NULL COMMENT '基金托管人',
    fund_type       VARCHAR(20)   DEFAULT NULL COMMENT '基金类型(股票型/混合型/债券型等)',
    invest_type     VARCHAR(30)   DEFAULT NULL COMMENT '投资类型',
    found_date      VARCHAR(8)    DEFAULT NULL COMMENT '成立日期',
    list_date       VARCHAR(8)    DEFAULT NULL COMMENT '上市日期',
    delist_date     VARCHAR(8)    DEFAULT NULL COMMENT '退市日期',
    issue_amount    DECIMAL(20,4) DEFAULT NULL COMMENT '发行份额(亿份)',
    m_fee           DECIMAL(8,3)  DEFAULT NULL COMMENT '管理费率(%)',
    c_fee           DECIMAL(8,3)  DEFAULT NULL COMMENT '托管费率(%)',
    benchmark       VARCHAR(500)  DEFAULT NULL COMMENT '业绩比较基准',
    status          VARCHAR(4)    DEFAULT NULL COMMENT '状态: L存续 D摘牌',
    market          VARCHAR(4)    DEFAULT NULL COMMENT '市场: O场外 E场内',
    update_time     TIMESTAMP     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',
    PRIMARY KEY (ts_code),
    KEY idx_management (management),
    KEY idx_fund_type (fund_type)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='公募基金基础信息';
"""

INSERT_BASIC_SQL = """
REPLACE INTO public_fund_basic_t (
    ts_code, name, management, custodian, fund_type, invest_type, found_date,
    list_date, delist_date, issue_amount, m_fee, c_fee, benchmark, status, market
) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
"""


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


def ensure_tables(conn):
    """建表（如不存在）。"""
    with conn.cursor() as cur:
        cur.execute(CREATE_SQL)
        cur.execute(CREATE_BASIC_SQL)
    conn.commit()
    print('✅ 表 public_fund_stock_t / public_fund_basic_t 已就绪')


def _num(v):
    """安全转 float（None/NaN/非法值 → None）。"""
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


def fetch_page(pro, period, offset, limit):
    """拉取一页持仓数据，失败按 MAX_RETRY 次重试。"""
    last_err = None
    for attempt in range(1, MAX_RETRY + 1):
        try:
            return pro.fund_portfolio(period=period, offset=offset, limit=limit)
        except Exception as e:
            last_err = e
            print(f'  ⚠️ 重试 {attempt}/{MAX_RETRY} (period={period}, offset={offset}): {e}')
            time.sleep(2 * attempt)
    raise last_err


def sync_period(conn, pro, period, page_size, max_pages=0):
    """分页拉取一个报告期的全市场基金持仓并写入，返回 (写入行数, 页数)。"""
    offset, total, pages = 0, 0, 0
    while True:
        df = fetch_page(pro, period, offset, page_size)
        if df is None or df.empty:
            break
        rows = []
        for _, r in df.iterrows():
            fund_code = _text(r.get('ts_code'))
            symbol = _text(r.get('symbol'))
            if not fund_code or not symbol:
                continue
            rows.append((
                fund_code,
                _text(r.get('end_date')) or period,
                symbol,
                _text(r.get('ann_date')),
                _num(r.get('mkv')),
                _num(r.get('amount')),
                _num(r.get('stk_mkv_ratio')),
                _num(r.get('stk_float_ratio')),
            ))
        if rows:
            with conn.cursor() as cur:
                cur.executemany(INSERT_SQL, rows)
            conn.commit()
            total += len(rows)

        pages += 1
        got = len(df)
        offset += got
        print(f'  报告期 {period} 第 {pages} 页: 返回 {got} 条，有效写入 {len(rows)} 条，累计 {total} 条')
        if got < page_size:
            break
        if max_pages and pages >= max_pages:
            print(f'  已达到最大页数限制 {max_pages}，提前结束')
            break
        time.sleep(API_SLEEP)
    return total, pages


def fetch_basic_page(pro, offset, limit):
    """拉取一页公募基金基础信息，失败按 MAX_RETRY 次重试。"""
    last_err = None
    for attempt in range(1, MAX_RETRY + 1):
        try:
            return pro.fund_basic(market='O', offset=offset, limit=limit)
        except Exception as e:
            last_err = e
            print(f'  ⚠️ 重试 {attempt}/{MAX_RETRY} (fund_basic offset={offset}): {e}')
            time.sleep(2 * attempt)
    raise last_err


def sync_fund_basic(conn, pro, page_size, max_pages=0):
    """分页拉取全部场外公募基金基础信息并写入 public_fund_basic_t，返回 (写入行数, 页数)。"""
    offset, total, pages = 0, 0, 0
    while True:
        df = fetch_basic_page(pro, offset, page_size)
        if df is None or df.empty:
            break
        rows = []
        for _, r in df.iterrows():
            ts_code = _text(r.get('ts_code'))
            if not ts_code:
                continue
            rows.append((
                ts_code,
                _text(r.get('name')),
                _text(r.get('management')),
                _text(r.get('custodian')),
                _text(r.get('fund_type')),
                _text(r.get('invest_type')),
                _text(r.get('found_date')),
                _text(r.get('list_date')),
                _text(r.get('delist_date')),
                _num(r.get('issue_amount')),
                _num(r.get('m_fee')),
                _num(r.get('c_fee')),
                _text(r.get('benchmark')),
                _text(r.get('status')),
                _text(r.get('market')),
            ))
        if rows:
            with conn.cursor() as cur:
                cur.executemany(INSERT_BASIC_SQL, rows)
            conn.commit()
            total += len(rows)

        pages += 1
        got = len(df)
        offset += got
        print(f'  基金基础信息 第 {pages} 页: 返回 {got} 条，有效写入 {len(rows)} 条，累计 {total} 条')
        if got < page_size:
            break
        if max_pages and pages >= max_pages:
            print(f'  已达到最大页数限制 {max_pages}，提前结束')
            break
        time.sleep(API_SLEEP)
    return total, pages


def main():
    parser = argparse.ArgumentParser(description='获取公募基金基础信息与持仓数据并写入数据库')
    parser.add_argument('--period', help='指定报告期 YYYYMMDD（如 20260930）')
    parser.add_argument('--periods', type=int, default=1, help='回补最近 N 个报告期（默认 1）')
    parser.add_argument('--limit', type=int, default=PAGE_SIZE, help=f'每页条数（默认 {PAGE_SIZE}，接口上限 8000）')
    parser.add_argument('--max-pages', type=int, default=0, help='最多拉取页数（0=不限，调试用）')
    parser.add_argument('--skip-basic', action='store_true', help='只更新持仓明细，不更新基金基础信息')
    args = parser.parse_args()

    periods = [args.period] if args.period else recent_periods(max(1, args.periods))
    print('=' * 70)
    print('📊 公募基金数据更新任务 (fund_basic / fund_portfolio)')
    print('=' * 70)
    print(f'📅 待同步报告期: {", ".join(periods)}')

    conn = get_mysql_connection()
    if not conn:
        print('❌ 数据库连接失败')
        sys.exit(1)

    pro = ts.pro_api(TS_TOKEN)
    try:
        ensure_tables(conn)
        if not args.skip_basic:
            print('\n[1/2] 拉取公募基金基础信息 ...')
            basic_total, basic_pages = sync_fund_basic(
                conn, pro, max(1, args.limit), args.max_pages)
            print(f'✅ 基金基础信息完成：{basic_pages} 页 / {basic_total} 条')

        print('\n[2/2] 拉取基金持仓明细 ...')
        grand_total = 0
        for period in periods:
            print(f'⬇️  拉取报告期 {period} 的基金持仓 ...')
            total, pages = sync_period(conn, pro, period, max(1, args.limit), args.max_pages)
            grand_total += total
            if total == 0:
                print(f'⚠️  报告期 {period} 未获取到数据（可能尚未披露）')
            else:
                print(f'✅ 报告期 {period} 完成：{pages} 页 / {total} 条')
        print(f'🎉 全部完成：共写入 {grand_total} 条基金持仓记录')
    finally:
        close_connection(conn)


if __name__ == '__main__':
    main()
#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
基金规模（份额）数据更新任务 (update_public_fund_share.py)

数据来源（Tushare）：
  基金规模数据: https://tushare.pro/document/2?doc_id=207  (fund_share)

接口返回 ts_code / trade_date / fd_share(万份) / fund_type / market，
按 trade_date + market 查询时单次最多约 3000 行，全市场需 offset/limit 分页。

写入 public_fund_share_t 表（主键 ts_code + trade_date，REPLACE INTO 幂等），
供「基金和ETF专区 - 公募基金」页面展示各基金最新份额。

用法：
  .venv/bin/python update_public_fund_share.py                        # 最近交易日，场外+沪深场内全量
  .venv/bin/python update_public_fund_share.py --date 20260930        # 指定日期
  .venv/bin/python update_public_fund_share.py --markets O            # 只同步场外基金
  .venv/bin/python update_public_fund_share.py --ts-code 011613.OF    # 单只基金全部历史份额
"""

import argparse
import os
import sys
import time
from datetime import datetime, timedelta

import tushare as ts

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from module_mysql_connection import get_mysql_connection, close_connection

TS_TOKEN = '228556619d635e28811329f4ecf6c70ae9ab57cc7a4e4d9b3b540ff3'
PAGE_SIZE = 3000          # 单次最大约 3000 行
MAX_RETRY = 3
API_SLEEP = 0.5
DEFAULT_MARKETS = ('O', 'SH', 'SZ')   # O 场外基金，SH/SZ 场内基金（含 ETF）

CREATE_SQL = """
CREATE TABLE IF NOT EXISTS public_fund_share_t (
    ts_code      VARCHAR(12)   NOT NULL COMMENT '基金代码',
    trade_date   VARCHAR(8)    NOT NULL COMMENT '交易(变动)日期',
    fd_share     DECIMAL(24,4) DEFAULT NULL COMMENT '基金份额(万份)',
    fund_type    VARCHAR(20)   DEFAULT NULL COMMENT '基金类型(接口返回，场外多为空)',
    market       VARCHAR(4)    DEFAULT NULL COMMENT '市场: O场外 SH上交所 SZ深交所',
    update_time  TIMESTAMP     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',
    PRIMARY KEY (ts_code, trade_date),
    KEY idx_trade_date (trade_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='基金规模(份额)';
"""

INSERT_SQL = """
REPLACE INTO public_fund_share_t (ts_code, trade_date, fd_share, fund_type, market)
VALUES (%s, %s, %s, %s, %s)
"""


def ensure_table(conn):
    with conn.cursor() as cur:
        cur.execute(CREATE_SQL)
    conn.commit()
    print('✅ 表 public_fund_share_t 已就绪')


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


def fetch_page(pro, offset, limit, trade_date=None, market=None, ts_code=None):
    """拉取一页份额数据，失败按 MAX_RETRY 次重试。"""
    last_err = None
    for attempt in range(1, MAX_RETRY + 1):
        try:
            if ts_code:
                return pro.fund_share(ts_code=ts_code, offset=offset, limit=limit)
            return pro.fund_share(trade_date=trade_date, market=market,
                                  offset=offset, limit=limit)
        except Exception as e:
            last_err = e
            print(f'  ⚠️ 重试 {attempt}/{MAX_RETRY} (offset={offset}): {e}')
            time.sleep(2 * attempt)
    raise last_err


def save_rows(conn, df):
    """把一页数据写入 public_fund_share_t，返回写入行数。"""
    if df is None or df.empty:
        return 0
    rows = []
    for _, r in df.iterrows():
        ts_code = _text(r.get('ts_code'))
        trade_date = _text(r.get('trade_date'))
        if not ts_code or not trade_date:
            continue
        rows.append((ts_code, trade_date, _num(r.get('fd_share')),
                     _text(r.get('fund_type')), _text(r.get('market'))))
    if rows:
        with conn.cursor() as cur:
            cur.executemany(INSERT_SQL, rows)
        conn.commit()
    return len(rows)


def sync_by_date(conn, pro, trade_date, market, page_size, max_pages=0):
    """分页拉取某交易日某市场的全部基金份额，返回 (写入行数, 页数)。"""
    offset, total, pages = 0, 0, 0
    while True:
        df = fetch_page(pro, offset, page_size, trade_date=trade_date, market=market)
        if df is None or df.empty:
            break
        n = save_rows(conn, df)
        total += n
        pages += 1
        offset += len(df)
        print(f'  {trade_date} market={market} 第 {pages} 页: 返回 {len(df)} 条，'
              f'写入 {n} 条，累计 {total} 条')
        if len(df) < page_size:
            break
        if max_pages and pages >= max_pages:
            print(f'  已达到最大页数限制 {max_pages}，提前结束')
            break
        time.sleep(API_SLEEP)
    return total, pages


def sync_by_fund(conn, pro, ts_code, page_size):
    """分页拉取单只基金全部历史份额，返回 (写入行数, 页数)。"""
    offset, total, pages = 0, 0, 0
    while True:
        df = fetch_page(pro, offset, page_size, ts_code=ts_code)
        if df is None or df.empty:
            break
        n = save_rows(conn, df)
        total += n
        pages += 1
        offset += page_size
        print(f'  {ts_code} 第 {pages} 页: 写入 {n} 条，累计 {total} 条')
        if len(df) < page_size:
            break
        time.sleep(API_SLEEP)
    return total, pages


def pick_latest_date(pro, market, max_lookback=45):
    """从最近交易日起往前探测，返回第一个有份额数据的交易日。

    份额数据并非每个交易日都有（场外基金多在季度末/月度更新，接口常滞后），
    因此不能直接取最近交易日，需要回退探测。
    """
    today = datetime.now().strftime('%Y%m%d')
    start = (datetime.now() - timedelta(days=180)).strftime('%Y%m%d')
    df = pro.trade_cal(exchange='SSE', start_date=start, end_date=today, is_open='1')
    dates = sorted(df['cal_date'].astype(str).tolist(), reverse=True) if df is not None and not df.empty else [today]
    for d in dates[:max_lookback]:
        try:
            probe = pro.fund_share(trade_date=d, market=market, limit=1)
        except Exception as e:
            print(f'  ⚠️ 探测 {d} 失败: {e}')
            continue
        if probe is not None and not probe.empty:
            print(f'🔍 最近有份额数据的交易日: {d}')
            return d
        time.sleep(API_SLEEP)
    return dates[0] if dates else today


def main():
    parser = argparse.ArgumentParser(description='获取基金规模(份额)数据并写入 public_fund_share_t')
    parser.add_argument('--date', help='指定交易日期 YYYYMMDD（默认最近交易日）')
    parser.add_argument('--markets', default=','.join(DEFAULT_MARKETS),
                        help=f'市场代码，逗号分隔（默认 {",".join(DEFAULT_MARKETS)}）')
    parser.add_argument('--ts-code', help='只同步该基金的全部历史份额（如 011613.OF）')
    parser.add_argument('--limit', type=int, default=PAGE_SIZE, help=f'每页条数（默认 {PAGE_SIZE}）')
    parser.add_argument('--max-pages', type=int, default=0, help='最多拉取页数（0=不限，调试用）')
    args = parser.parse_args()

    print('=' * 70)
    print('📊 基金规模(份额)数据更新任务 (fund_share)')
    print('=' * 70)

    conn = get_mysql_connection()
    if not conn:
        print('❌ 数据库连接失败')
        sys.exit(1)

    pro = ts.pro_api(TS_TOKEN)
    try:
        ensure_table(conn)
        page_size = max(1, args.limit)

        if args.ts_code:
            print(f'⬇️  拉取 {args.ts_code} 的全部历史份额 ...')
            total, pages = sync_by_fund(conn, pro, args.ts_code, page_size)
            print(f'🎉 完成：{pages} 页 / {total} 条')
            return

        markets = [m.strip().upper() for m in args.markets.split(',') if m.strip()]
        print(f'📅 交易日期: {args.date or "各市场自动探测"}　📂 市场: {", ".join(markets)}')
        grand_total = 0
        for market in markets:
            # 各市场披露节奏不同（场外份额多在季末、场内几乎每日更新），
            # 日期必须按市场分别探测，否则会拿场外的滞后日期去写场内数据
            trade_date = args.date or pick_latest_date(pro, market)
            if not trade_date:
                print(f'⚠️  market={market} 未找到可用交易日期，跳过')
                continue
            print(f'⬇️  拉取 {trade_date} market={market} 的基金份额 ...')
            total, pages = sync_by_date(conn, pro, trade_date, market,
                                        page_size, args.max_pages)
            grand_total += total
            if total == 0:
                print(f'⚠️  {trade_date} market={market} 未获取到数据')
            else:
                print(f'✅ {trade_date} market={market} 完成：{pages} 页 / {total} 条')
        print(f'🎉 全部完成：共写入 {grand_total} 条基金份额记录')
    finally:
        close_connection(conn)


if __name__ == '__main__':
    main()
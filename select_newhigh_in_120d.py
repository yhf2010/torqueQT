#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
选股策略: 120日新高选股策略

从 stock_daily_t 表查出最近 120 天股票交易数据，从 stock_daily_basic_info_t 表查询总市值，
通过 ts_code + trade_date 关联，选出同时满足以下条件的股票：
1. 有效交易日 ≥ 120 日（NEWHIGH_WINDOW）。
2. 最新日总市值 ≥ 100 亿。
3. 前 119 日收盘价不含 0 值（脏数据保护）。
4. 前 119 日区间振幅（最高收盘 - 最低收盘）/ 最低收盘 ≤ 30%。
5. 最近 1 个交易日收盘价超过前 119 日最高收盘价（创 120 日新高）。
6. 最近 1 个交易日涨幅（(close - 前一日收盘价) / 前一日收盘价）> 5%。
7. 最近 1 个交易日成交额 amount × 1000 > 5 亿。

过滤条件采用 STOCK_FILTERS 注册表方式（参考 find_ma5_shape_similar.py），
新增条件只需追加一个 _filter_xxx 函数与一行注册；apply_filters 统一执行并返回未通过原因。

选股结果写入 strategy_selected_stock_daily_t 表（便于回测）。
"""

import pandas as pd
from datetime import datetime, timedelta

from module_mysql_connection import get_mysql_connection, close_connection
from module_insert_strategy_selected_record import record_selected_stocks

STRATEGY_NAME = '120日新高选股策略'   # 入库策略名（页面展示与数据库统一使用）


def get_date_170_days_ago() -> str:
    """获取200个自然日之前的日期，确保能取出120个交易日"""
    date_200_days_ago = datetime.now() - timedelta(days=200)
    return date_200_days_ago.strftime('%Y%m%d')


def get_trade_date() -> str:
    now = datetime.now()
    hour = now.hour
    if 0 <= hour < 15:
        target_date = now - timedelta(days=1)
        return target_date.strftime('%Y%m%d')
    else:
        return now.strftime('%Y%m%d')


def get_stock_data(conn) -> pd.DataFrame:
    date_170_days_ago = get_date_170_days_ago()
    try:
        cursor = conn.cursor()
        sql = """
            SELECT
                d.ts_code,
                d.trade_date,
                d.open,
                d.high,
                d.low,
                d.close,
                d.vol,
                d.amount,
                d.short_strength_score,
                b.total_mv,
                i.stock_name
            FROM stock_daily_t d
            LEFT JOIN stock_daily_basic_info_t b
                   ON d.ts_code = b.ts_code AND d.trade_date = b.trade_date
            LEFT JOIN stock_info_t i ON d.ts_code = i.ts_code COLLATE utf8mb4_unicode_ci
            WHERE d.trade_date >= %s
            ORDER BY d.ts_code, d.trade_date
        """
        cursor.execute(sql, (date_170_days_ago,))
        rows = cursor.fetchall()
        columns = [desc[0] for desc in cursor.description]

        if rows and isinstance(rows[0], dict):
            df = pd.DataFrame(rows)
        else:
            df = pd.DataFrame(rows, columns=columns)

        return df
    except Exception as e:
        print(f"❌ 获取股票数据失败: {e}")
        return pd.DataFrame()


# ---------- 灵活过滤条件（新增条件只需在 STOCK_FILTERS 中追加一行） ----------
NEWHIGH_WINDOW = 120          # 区间窗口（最近120个交易日）
MAX_AMPLITUDE = 30.0          # 前119日收盘区间振幅上限（%）
MIN_GAIN = 5.0                # 最新日涨幅下限（%）
MIN_TOTAL_MV_WAN = 1_000_000  # 最新日总市值下限（万元）= 100亿
MIN_AMOUNT_YI = 5.0           # 最新日成交额下限（亿元）；amount单位千元，amount×1000为元


def build_context(group):
    """计算单只股票的区间新高特征上下文（group 为按日期升序、已取近120日的 DataFrame）。

    数值口径与原实现一致：max/min 由 pandas 计算（自动跳过 NaN），
    数据缺失产生的 NaN 在比较时一律不拦截，由各过滤函数按原语义判定。
    """
    # 数据不足 2 个交易日（新股/长期停牌仅 1 根K线）无法计算涨跌幅，跳过
    if len(group) < 2:
        return None
    latest = group.iloc[-1]
    previous = group.iloc[:-1]

    latest_mv = None
    for _, r in reversed(list(group.iterrows())):
        mv = r.get('total_mv')
        if mv is not None and mv > 0:
            latest_mv = float(mv)
            break

    max_close_119 = previous['close'].max()
    min_close_119 = previous['close'].min()
    prev_close = group.iloc[-2]['close']
    gain = ((latest['close'] - prev_close) / prev_close * 100
            if prev_close and prev_close != 0 else float('nan'))
    amplitude = ((max_close_119 - min_close_119) / min_close_119 * 100
                 if min_close_119 and min_close_119 != 0 else float('nan'))

    return {
        'bars': len(group),
        'ts_code': group.iloc[0]['ts_code'],
        'latest_close': latest['close'],
        'latest_amount': latest['amount'],
        'latest_mv': latest_mv,
        'max_close_119': max_close_119,
        'min_close_119': min_close_119,
        'amplitude': amplitude,
        'gain': gain,
        'stock_name': group.iloc[0].get('stock_name', ''),
        'short_strength_score': (float(latest['short_strength_score'])
                                 if latest.get('short_strength_score') is not None else None),
    }


def _filter_enough_bars(ctx):
    """有效交易日不少于120日（不足120日无法定义120日新高）。"""
    return ctx['bars'] >= NEWHIGH_WINDOW


def _filter_close_nonzero(ctx):
    """前119日收盘价不含0值（最低收盘>0即保证全部为正）。"""
    return ctx['min_close_119'] is not None and ctx['min_close_119'] != 0 \
        and ctx['max_close_119'] is not None and ctx['max_close_119'] != 0


def _filter_amplitude(ctx):
    """前119日收盘区间振幅 ≤ 30%。"""
    return ctx['amplitude'] <= MAX_AMPLITUDE


def _filter_new_high(ctx):
    """最新收盘价严格突破前119日最高收盘价（创120日收盘新高）。"""
    return ctx['latest_close'] > ctx['max_close_119']


def _filter_gain(ctx):
    """最新日涨幅 > 5%。"""
    return ctx['gain'] > MIN_GAIN


def _filter_amount(ctx):
    """最新日成交额 > 5亿。"""
    return ctx['latest_amount'] * 1000 > MIN_AMOUNT_YI * 1e8


def _filter_min_market_cap(ctx):
    """最新日总市值 >= 100亿（万元口径）。"""
    mv = ctx.get('latest_mv')
    return mv is not None and mv >= MIN_TOTAL_MV_WAN


# 过滤条件注册表：每个条件为 (淘汰原因名称, 函数)；函数入参为单只股票的特征上下文 ctx，返回 True=通过
STOCK_FILTERS = [
    (f'最新日总市值<{MIN_TOTAL_MV_WAN/10000:.0f}亿', _filter_min_market_cap),
    (f'有效交易日不足{NEWHIGH_WINDOW}日', _filter_enough_bars),
    ('前119日收盘价存在0值', _filter_close_nonzero),
    (f'区间振幅>{MAX_AMPLITUDE:g}%', _filter_amplitude),
    ('最新收盘未创120日新高', _filter_new_high),
    (f'最新日涨幅<={MIN_GAIN:g}%', _filter_gain),
    (f'最新日成交额<={MIN_AMOUNT_YI:g}亿', _filter_amount),
]


def apply_filters(ctx):
    """依次执行 STOCK_FILTERS 中的全部过滤条件，返回 (是否通过, 未通过的条件名列表)。"""
    reasons = [name for name, fn in STOCK_FILTERS if not fn(ctx)]
    return (len(reasons) == 0), reasons


def analyze_newhigh_stocks(df: pd.DataFrame) -> list:
    qualified_stocks = []
    cnt_filtered = {}    # 各过滤条件淘汰数（一只股票可同时计入多个条件）

    grouped = df.groupby('ts_code')

    for ts_code, group in grouped:
        group = group.sort_values('trade_date').reset_index(drop=True)

        # 取最近120个交易日
        if len(group) > NEWHIGH_WINDOW:
            group = group.tail(NEWHIGH_WINDOW).reset_index(drop=True)

        for col in ('close', 'open', 'high', 'vol', 'amount'):
            group[col] = pd.to_numeric(group[col], errors='coerce')

        # 特征上下文 + 注册式过滤
        ctx = build_context(group)
        if ctx is None:
            cnt_filtered['数据不足'] = cnt_filtered.get('数据不足', 0) + 1
            continue
        ok, reasons = apply_filters(ctx)
        if not ok:
            for name in reasons:
                cnt_filtered[name] = cnt_filtered.get(name, 0) + 1
            continue

        break_ratio = (ctx['latest_close'] - ctx['max_close_119']) \
            / ctx['max_close_119'] * 100

        qualified_stocks.append({
            'ts_code': ts_code,
            'stock_name': ctx['stock_name'],
            'latest_close': ctx['latest_close'],
            'max_close_119': ctx['max_close_119'],
            'break_ratio': break_ratio,
            'gain': ctx['gain']
        })

    # ---------- 漏斗统计 ----------
    print("\n" + "=" * 60)
    print("120日区间新高选股策略 · 过滤漏斗")
    print("-" * 40)
    print(f"  股票总数量:                 {grouped.ngroups}")
    for name, cnt in cnt_filtered.items():
        print(f"  - 过滤[{name}] 淘汰: {cnt}")
    print("-" * 40)
    print(f"  最终选出:                   {len(qualified_stocks)}")
    print("=" * 60)

    return qualified_stocks


def main():
    print("=" * 60)
    print("📊 区间新高选股模型")
    print("=" * 60)

    trade_date = get_trade_date()
    print(f"\n⏰ 当前时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"📅 输出日期: {trade_date} (前一日)")

    print("\n🔌 步骤1: 连接数据库...")
    conn = get_mysql_connection()
    if not conn:
        print("❌ 数据库连接失败")
        return

    print("🔌 正在连接数据库: root@localhost:3306/stock_daily_db")
    print("✅ 数据库连接成功！")

    print("\n📋 步骤2: 获取股票数据...")
    df = get_stock_data(conn)
    if df.empty:
        print("❌ 没有获取到数据")
        close_connection(conn)
        return

    print(f"   ✅ 获取到 {len(df)} 条记录")

    print("\n📈 步骤3: 分析区间新高股票...")
    results = analyze_newhigh_stocks(df)
    print(f"   ✅ 找到 {len(results)} 只符合条件的股票")

    if results:
        print("\n📊 符合条件的股票列表:")
        print("-" * 80)
        print(f"{'股票代码':<12} {'股票名称':<15} {'最新收盘':<10} {'120日收盘最高':<12} {'突破幅度':<10} {'涨幅(%)':<10}")
        print("-" * 80)

        for r in results[:20]:
            print(f"{r['ts_code']:<12} {r['stock_name']:<15} "
                  f"{r['latest_close']:>8.2f}   "
                  f"{r['max_close_119']:>10.2f}   "
                  f"{r['break_ratio']:>7.2f}%   "
                  f"{r['gain']:>7.2f}%")

    # 步骤4: 选股结果入库（便于回测）；无结果时清除该策略当天旧记录
    selection_date = str(df['trade_date'].max())
    if results:
        record_selected_stocks(
            STRATEGY_NAME,
            [{'ts_code': r['ts_code'], 'selected': 1} for r in results],
            selection_date)
    else:
        record_selected_stocks(STRATEGY_NAME, [], selection_date)

    print(f"\n🎉 选股完成！共选出 {len(results)} 只股票")
    close_connection(conn)


if __name__ == "__main__":
    main()
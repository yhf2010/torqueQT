#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
选股策略: 40日ma30走平选股

从 stock_daily_t 读取最近约 200 个自然日的日线（不足则取实际可得数据），
按 ts_code 分组后计算 MA30 与斜率，选出同时满足以下条件的股票：

1. 最近一个交易日的总市值 > 100 亿（stock_daily_basic_info_t.total_mv，单位万元）。
2. 近 40 个交易日按 20 个交易日分两段，两段 MA30 斜率角度均满足 -5度 < 角度 < 10度
   （口径与 K 线【+测斜率】一致：角度 = atan(MA30 日均涨幅%)，
   即 MA30 走平为 0 度、日均涨 0.176% 约为 10 度；
   第1段 (MA30_20日前 - MA30_40日前) / 20，第2段 (MA30_最新 - MA30_20日前) / 20）。
3. 最近 3 个交易日中至少有一个交易日涨幅 > 5%
   （涨幅 = (close - 前一日close) / 前一日close × 100，使用数据库 pct_chg）。

选股结果写入 strategy_selected_stock_daily_t 表（便于回测）。
"""

import math
import pandas as pd
from datetime import datetime, timedelta

from module_mysql_connection import get_mysql_connection, close_connection
from module_insert_strategy_selected_record import record_selected_stocks

STRATEGY_NAME = "40日ma30走平选股"

MA_PERIOD = 30            # 均线周期
SLOPE_WINDOW = 40         # 斜率统计总窗口（交易日）
SEGMENT_DAYS = 20         # 分段长度（交易日），40 日窗口分为 2 段
MIN_ANGLE_DEG = -5.0      # 每段 MA30 斜率角度下限（度，严格大于）
MAX_ANGLE_DEG = 10.0      # 每段 MA30 斜率角度上限（度，严格小于）
MIN_TOTAL_MV_WAN = 100 * 10000   # 总市值下限（万元）= 100 亿
MIN_GAIN = 5.0            # 最近3日单日涨幅下限（%）
RECENT_GAIN_DAYS = 3      # 最近涨幅观察天数
MIN_BARS = MA_PERIOD + SLOPE_WINDOW   # 至少 70 根日线才能取到 40 日前的 MA30


def get_date_200_days_ago() -> str:
    """取 200 个自然日前的日期，确保能覆盖 30 日均线 + 40 日斜率窗口。"""
    return (datetime.now() - timedelta(days=200)).strftime('%Y%m%d')


def get_stock_data(conn) -> pd.DataFrame:
    """读取近期日线 + 同日总市值 + 股票名称。"""
    try:
        cursor = conn.cursor()
        sql = """
            SELECT
                d.ts_code,
                d.trade_date,
                d.close,
                d.pct_chg,
                b.total_mv,
                i.stock_name
            FROM stock_daily_t d
            LEFT JOIN stock_daily_basic_info_t b
                   ON d.ts_code = b.ts_code AND d.trade_date = b.trade_date
            LEFT JOIN stock_info_t i ON d.ts_code = i.ts_code COLLATE utf8mb4_unicode_ci
            WHERE d.trade_date >= %s
            ORDER BY d.ts_code, d.trade_date
        """
        cursor.execute(sql, (get_date_200_days_ago(),))
        rows = cursor.fetchall()
        columns = [desc[0] for desc in cursor.description]
        if rows and isinstance(rows[0], dict):
            return pd.DataFrame(rows)
        return pd.DataFrame(rows, columns=columns)
    except Exception as e:
        print(f"❌ 获取股票数据失败: {e}")
        return pd.DataFrame()


def ma30_slope_angle(ma_from, ma_to, days=SEGMENT_DAYS):
    """把 MA30 两点斜率换算为角度（度），口径与 K 线【测斜率】一致。

    角度 = atan(MA30 日均涨幅%)：走平为 0 度，日均涨 0.176% 约为 10 度。
    用段内两端 MA30 均值为基准做归一化，避免股价量级影响。
    """
    try:
        ma_from = float(ma_from)
        ma_to = float(ma_to)
    except (TypeError, ValueError):
        return None
    if ma_from <= 0 or ma_to <= 0:
        return None
    daily_pct = (ma_to - ma_from) / days / ((ma_from + ma_to) / 2) * 100
    return math.degrees(math.atan(daily_pct))


def analyze_ma30_slope(df: pd.DataFrame) -> list:
    """按股票计算 MA30 斜率并执行三项过滤，返回入选股票列表。"""
    results = []
    total_stocks = 0
    cnt_mv = 0        # 通过市值条件
    cnt_slope = 0     # 通过斜率条件（市值之后）
    cnt_gain = 0      # 通过近3日涨幅条件（斜率之后）

    for ts_code, group in df.groupby('ts_code'):
        total_stocks += 1
        group = group.sort_values('trade_date').reset_index(drop=True)
        group['close'] = pd.to_numeric(group['close'], errors='coerce')
        group['pct_chg'] = pd.to_numeric(group['pct_chg'], errors='coerce')
        group['total_mv'] = pd.to_numeric(group['total_mv'], errors='coerce')
        group = group.dropna(subset=['close']).reset_index(drop=True)

        if len(group) < MIN_BARS:
            continue

        latest = group.iloc[-1]
        total_mv = latest['total_mv']
        # 条件1：最近一个交易日总市值 > 100 亿
        if pd.isna(total_mv) or total_mv <= MIN_TOTAL_MV_WAN:
            continue
        cnt_mv += 1

        # 条件2：近 40 个交易日分 2 段（每段 20 日），两段 MA30 角度均在 (-5, 10) 度
        ma30 = group['close'].rolling(MA_PERIOD).mean()
        ma_start = ma30.iloc[-SLOPE_WINDOW - 1]          # 40 个交易日前
        ma_mid = ma30.iloc[-SEGMENT_DAYS - 1]            # 20 个交易日前
        ma_end = ma30.iloc[-1]                           # 最新
        if pd.isna(ma_start) or pd.isna(ma_mid) or pd.isna(ma_end):
            continue
        slope_1 = (ma_mid - ma_start) / SEGMENT_DAYS
        slope_2 = (ma_end - ma_mid) / SEGMENT_DAYS
        angle_1 = ma30_slope_angle(ma_start, ma_mid)
        angle_2 = ma30_slope_angle(ma_mid, ma_end)
        if angle_1 is None or angle_2 is None:
            continue
        if not (MIN_ANGLE_DEG < angle_1 < MAX_ANGLE_DEG
                and MIN_ANGLE_DEG < angle_2 < MAX_ANGLE_DEG):
            continue
        cnt_slope += 1

        # 条件3：最近3个交易日至少一天涨幅 > 5%
        recent_gain = group['pct_chg'].tail(RECENT_GAIN_DAYS).max()
        if pd.isna(recent_gain) or recent_gain <= MIN_GAIN:
            continue
        cnt_gain += 1

        results.append({
            'ts_code': ts_code,
            'stock_name': latest.get('stock_name') or '',
            'latest_close': float(latest['close']),
            'total_mv_yi': float(total_mv) / 10000,
            'ma30': float(ma_end),
            'slope_1': float(slope_1),
            'slope_2': float(slope_2),
            'slope': float((slope_1 + slope_2) / 2),   # 两段平均斜率（元/交易日）
            'angle_1': float(angle_1),
            'angle_2': float(angle_2),
            'angle': float((angle_1 + angle_2) / 2),    # 两段平均角度，用于排序
            'recent_gain': float(recent_gain),
        })

    results.sort(key=lambda r: r['angle'], reverse=True)

    print("\n" + "=" * 60)
    print("40日ma30走平选股策略 · 过滤漏斗")
    print("-" * 40)
    print(f"  股票总数量:                       {total_stocks}")
    print(f"  - 总市值>100亿:                   {cnt_mv}")
    print(f"  - 近{SLOPE_WINDOW}日两段MA30角度均在({MIN_ANGLE_DEG:g},{MAX_ANGLE_DEG:g})度: {cnt_slope}")
    print(f"  - 近3日至少一天涨幅>{MIN_GAIN:g}%: {cnt_gain}")
    print("-" * 40)
    print(f"  最终选出:                         {len(results)}")
    print("=" * 60)
    return results


def analyze_for_backtest(df, target_date=None):
    """回测扫描入口：直接复用 analyze_ma30_slope 的三项过滤，只返回 ts_code/stock_name。"""
    if df is None or len(df) == 0:
        return []
    return [{'ts_code': r['ts_code'], 'stock_name': r.get('stock_name') or ''}
            for r in analyze_ma30_slope(df)]


def main():
    print("=" * 60)
    print("📊 40日ma30走平选股模型")
    print("=" * 60)
    print(f"\n⏰ 当前时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")

    print("\n🔌 步骤1: 连接数据库...")
    conn = get_mysql_connection()
    if not conn:
        print("❌ 数据库连接失败")
        return
    print("✅ 数据库连接成功！")

    print("\n📋 步骤2: 获取股票数据...")
    df = get_stock_data(conn)
    if df.empty:
        print("❌ 没有获取到数据")
        close_connection(conn)
        return
    print(f"   ✅ 获取到 {len(df)} 条记录")

    print("\n📈 步骤3: 计算 MA30 斜率并筛选...")
    results = analyze_ma30_slope(df)
    print(f"   ✅ 找到 {len(results)} 只符合条件的股票")

    if results:
        print("\n📊 符合条件的股票列表（按角度降序，前20只）:")
        print("-" * 88)
        print(f"{'股票代码':<12} {'股票名称':<12} {'收盘':>8} {'总市值(亿)':>11} "
              f"{'MA30':>9} {'角度1':>8} {'角度2':>8} {'3日最大涨幅':>10}")
        print("-" * 98)
        for r in results[:20]:
            print(f"{r['ts_code']:<12} {r['stock_name']:<12} "
                  f"{r['latest_close']:>8.2f} {r['total_mv_yi']:>10.2f} "
                  f"{r['ma30']:>9.2f} {r['angle_1']:>7.2f}° {r['angle_2']:>7.2f}° "
                  f"{r['recent_gain']:>9.2f}%")

        # 选股结果入库（便于回测）；无结果时清除该策略当天旧记录
        selection_date = str(df['trade_date'].max())
        record_selected_stocks(
            STRATEGY_NAME,
            [{'ts_code': r['ts_code'], 'stock_name': r['stock_name'], 'selected': 1}
             for r in results],
            selection_date)
    else:
        record_selected_stocks(STRATEGY_NAME, [], str(df['trade_date'].max()))

    print(f"\n🎉 选股完成！共选出 {len(results)} 只股票")
    close_connection(conn)


if __name__ == "__main__":
    main()

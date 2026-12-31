#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
选股策略: 2浪日线选股

识别「第一波放量上涨 → 缩量回调 → 再次启动」的二浪结构。
选股条件（STOCK_FILTERS 注册表逐条过滤，需全部满足）：
1. 流通市值 circ_mv ≥ 100 亿；参与计算的有效交易日 ≥ 45 日。
2. 近 40 个交易日（WAVE_WINDOW）存在有效二浪结构：
   1 浪起点取「窗口内最高收盘价之前的最低收盘价」（真实波段低点，不随窗口滑动漂移），
   第一波 ≥ 10 个交易日（MIN_FIRST_WAVE_DAYS），回调 ≥ 5 个交易日（MIN_ADJUST_DAYS）。
3. 第一波涨幅（波段末日收盘价相对首日收盘价）≥ 15%，且 1 浪起点至 1 浪顶涨幅须 > 20%
   （MIN_FIRST_WAVE_GAIN_STRICT，强势一浪门槛）。
4. 二浪底点（回调段最低收盘价）高于一浪起点收盘价至少 5%。
5. 回调期间收盘价未有效跌破 MA30（允许 10% 误差，即收盘价 ≥ 当日 MA30 × 0.9）。
6. 缩量回调：调整期平均成交额萎缩至放量上涨阶段平均成交额的 60% 以下
   （放量上涨阶段指成交额超过整个上涨期平均成交额 1.5 倍的交易日）。
7. 启动信号：最近一个交易日涨幅 ≥ 5%，或最近 3 个交易日内出现「波谷」。
8. 最近一个交易日总市值 total_mv ≥ 100 亿（1,000,000 万元）。
9. 最近一个交易日成交额 amount × 1000 > 5 亿。
（短线强弱得分条件已整体移除，无其他附加条件）

过滤条件采用 STOCK_FILTERS 注册表方式，新增条件只需追加一个过滤函数与一行注册。

选股结果写入 strategy_selected_stock_daily_t 表（便于回测）。
"""

import os
import sys
from datetime import datetime, timedelta

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from module_mysql_connection import get_mysql_connection, close_connection
from module_insert_strategy_selected_record import record_selected_stocks


STRATEGY_NAME='2浪日线选股'


def get_target_date():
    now = datetime.now()
    current_hour = now.hour
    if current_hour < 15:
        target_date = (now - timedelta(days=1)).strftime('%Y%m%d')
    else:
        target_date = now.strftime('%Y%m%d')
    return target_date


def read_stock_data(days=120):
    connection = get_mysql_connection()
    if not connection:
        print("❌ 数据库连接失败")
        return []

    target_date = get_target_date()
    start_date = (datetime.now() - timedelta(days=days + 30)).strftime('%Y%m%d')

    query_sql = """
    SELECT
        d.ts_code,
        d.trade_date,
        d.open,
        d.close,
        d.high,
        d.low,
        d.amount,
        d.pct_chg,
        d.short_strength_score,
        b.total_mv,
        b.circ_mv
    FROM stock_daily_t d
    LEFT JOIN stock_daily_basic_info_t b ON d.ts_code = b.ts_code AND d.trade_date = b.trade_date
    WHERE d.trade_date >= %s AND d.trade_date <= %s
    ORDER BY d.ts_code, d.trade_date
    """

    try:
        with connection.cursor() as cursor:
            cursor.execute(query_sql, (start_date, target_date))
            results = cursor.fetchall()
        connection.commit()
        print(f"✅ 成功读取 {len(results)} 条数据 ({start_date} ~ {target_date})")
        return results
    except Exception as e:
        print(f"❌ 查询数据失败: {e}")
        return []
    finally:
        close_connection(connection)


def calculate_ma(close_prices, period=30):
    if len(close_prices) < period:
        return None
    return sum(close_prices[-period:]) / period


def find_turning_points(records):
    """识别波峰和波谷"""
    turning_points = []
    if len(records) < 5:
        return turning_points
    
    close_prices = [r['close'] for r in records]
    
    for i in range(2, len(records) - 2):
        prev_prev = close_prices[i-2]
        prev = close_prices[i-1]
        curr = close_prices[i]
        next_ = close_prices[i+1]
        next_next = close_prices[i+2]
        
        # 判断波谷：当前价格低于前后两天
        if curr < prev and curr < next_ and curr <= prev_prev and curr <= next_next:
            turning_points.append({
                'index': i,
                'date': records[i]['trade_date'],
                'type': 'trough',
                'price': curr
            })
    
    return turning_points


# ---------- 灵活过滤条件（新增条件只需在 STOCK_FILTERS 中追加一行） ----------
MIN_BARS = 45                  # 参与计算的最少有效交易日数
WAVE_WINDOW = 40               # 二浪结构识别窗口（近40个交易日）
MIN_FIRST_WAVE_DAYS = 10       # 第一波至少10个交易日
MIN_ADJUST_DAYS = 5            # 回调至少5个交易日
MIN_CIRC_MV_WAN = 1_000_000    # 流通市值≥100亿（circ_mv单位万元）
MIN_TOTAL_MV_WAN = 1_000_000   # 总市值≥100亿（total_mv单位万元）
MIN_AMOUNT_YI = 5.0            # 最新日成交额>5亿
MIN_FIRST_WAVE_GAIN = 15.0     # 第一波涨幅≥15%
MIN_FIRST_WAVE_GAIN_STRICT = 20.0  # 第一波（1浪起→1浪顶）涨幅须>20%（更严格的强度门槛）
MIN_WAVE2_ABOVE_WAVE1_START = 5.0  # 二浪底点高于一浪起点至少5%
MA30_BREAK_TOLERANCE = 0.90    # 回调收盘价不低于当日MA30×0.9（允许10%误差）
MAX_ADJUST_VOL_RATIO = 0.60    # 调整期均量≤放量上涨阶段均量的60%
MIN_TODAY_GAIN = 5.0           # 最新日涨幅≥5%
MIN_SHORT_STRENGTH = 65.0      # 已废弃（短线强弱得分条件已整体移除）


def _filter_circ_mv(ctx):
    """流通市值≥100亿。"""
    return (ctx['circ_mv'] or 0) >= MIN_CIRC_MV_WAN


def _filter_wave_structure(ctx):
    """近40日存在有效二浪结构（第一波≥10日、回调≥5日、MA30可覆盖回调段）。"""
    return ctx['wave_ok']


def _filter_first_wave_gain(ctx):
    """第一波涨幅≥15%。"""
    return (ctx['wave_ok']
            and ctx['first_wave_gain'] is not None
            and ctx['first_wave_gain'] >= MIN_FIRST_WAVE_GAIN)


def _filter_first_wave_gain_strict(ctx):
    """1浪起点至1浪顶涨幅须>20%（强势一浪门槛）。"""
    return (ctx['wave_ok']
            and ctx['first_wave_gain'] is not None
            and ctx['first_wave_gain'] > MIN_FIRST_WAVE_GAIN_STRICT)


def _filter_wave2_above_wave1_start(ctx):
    """二浪底点高于一浪起点至少5%。"""
    return (ctx['wave_ok']
            and ctx['wave2_vs_wave1_start'] is not None
            and ctx['wave2_vs_wave1_start'] >= MIN_WAVE2_ABOVE_WAVE1_START)


def _filter_ma30_support(ctx):
    """回调期间收盘价未有效跌破MA30（允许10%误差）。"""
    return ctx['wave_ok'] and ctx['broke_ma30'] is False


def _filter_shrink_volume(ctx):
    """调整期平均成交额萎缩至放量上涨阶段的60%以下。"""
    return (ctx['wave_ok']
            and ctx['adjust_ratio'] is not None
            and ctx['adjust_ratio'] <= MAX_ADJUST_VOL_RATIO)


def _filter_start_signal(ctx):
    """最新日涨幅≥5%，或近3个交易日出现波谷。"""
    g = ctx['today_gain']
    return (g is not None and g >= MIN_TODAY_GAIN) or ctx['has_recent_trough']


def _filter_total_mv(ctx):
    """总市值≥100亿。"""
    return (ctx['total_mv'] or 0) >= MIN_TOTAL_MV_WAN


def _filter_amount(ctx):
    """最新日成交额>5亿（amount单位千元，amount×1000为元）。"""
    return (ctx['amount'] or 0) * 1000 > MIN_AMOUNT_YI * 1e8


# 过滤条件注册表：每个条件为 (淘汰原因名称, 函数)；函数入参为单只股票的特征上下文 ctx，返回 True=通过
STOCK_FILTERS = [
    (f'流通市值<{MIN_CIRC_MV_WAN / 10000:g}亿', _filter_circ_mv),
    ('近40日无有效二浪结构', _filter_wave_structure),
    (f'第一波涨幅<{MIN_FIRST_WAVE_GAIN:g}%', _filter_first_wave_gain),
    (f'1浪起点至1浪顶涨幅≤{MIN_FIRST_WAVE_GAIN_STRICT:g}%', _filter_first_wave_gain_strict),
    (f'2浪底点未高于1浪起点{MIN_WAVE2_ABOVE_WAVE1_START:g}%', _filter_wave2_above_wave1_start),
    ('回调收盘价有效跌破MA30(容差10%)', _filter_ma30_support),
    ('调整期量能未萎缩至放量期60%以下', _filter_shrink_volume),
    (f'今日涨幅<{MIN_TODAY_GAIN:g}%且近3日无波谷', _filter_start_signal),
    (f'总市值<{MIN_TOTAL_MV_WAN / 10000:g}亿', _filter_total_mv),
    (f'最新日成交额<={MIN_AMOUNT_YI:g}亿', _filter_amount),
]


def apply_filters(ctx):
    """依次执行 STOCK_FILTERS 中的全部过滤条件，返回 (是否通过, 未通过的条件名列表)。"""
    reasons = [name for name, fn in STOCK_FILTERS if not fn(ctx)]
    return (len(reasons) == 0), reasons


def build_context(records):
    """计算单只股票的二浪结构特征上下文。

    records 已按日期升序、剔除 close<=0 的脏数据、长度≥MIN_BARS。
    结构类前置条件不满足时 wave_ok=False，相关特征取 None，由对应过滤条件拦截。
    """
    latest = records[-1]
    prev = records[-2]

    ctx = {
        'latest': latest,
        'circ_mv': latest.get('circ_mv') or 0,
        'total_mv': latest.get('total_mv') or 0,
        'amount': latest.get('amount') or 0,
        'short_strength_score': latest.get('short_strength_score'),
        'today_gain': ((latest['close'] - prev['close']) / prev['close'] * 100
                       if prev['close'] > 0 else None),
        'has_recent_trough': False,
        'wave_ok': False,
        'first_wave_gain': None,
        'wave2_vs_wave1_start': None,
        'broke_ma30': None,
        'adjust_ratio': None,
    }

    # 近3个交易日是否出现波谷（在近15日序列内识别 turning_point）
    recent_records = records[-15:]
    for tp in find_turning_points(recent_records):
        if tp['index'] >= len(recent_records) - 3:
            ctx['has_recent_trough'] = True
            break

    # 二浪结构：以近40日最高价切分第一波 / 回调段
    recent_window = records[-WAVE_WINDOW:]
    close_window = [r['close'] for r in recent_window]
    max_index = close_window.index(max(close_window))
    # 1浪起点 = 最高点之前的最低收盘价（真实波段低点，而非固定的窗口首日收盘）
    base_window = recent_window[:max_index + 1]
    p0_index = min(range(len(base_window)), key=lambda i: base_window[i]['close'])
    first_wave = recent_window[p0_index:max_index + 1]
    adjustment = recent_window[max_index + 1:]
    if len(first_wave) < MIN_FIRST_WAVE_DAYS or len(adjustment) < MIN_ADJUST_DAYS:
        return ctx

    close_prices = [r['close'] for r in records]
    ma30_list = [calculate_ma(close_prices[:i], 30)
                 for i in range(30, len(close_prices) + 1)]
    if len(ma30_list) < len(adjustment):
        return ctx

    # 第一波涨幅（波段末日收盘价相对首日收盘价）
    first_wave_gain = ((first_wave[-1]['close'] - first_wave[0]['close'])
                       / first_wave[0]['close'] * 100)

    # 二浪底点（回调段最低收盘价）相对一浪起点的涨幅（%）
    wave2_low = min(r['close'] for r in adjustment)
    wave2_vs_wave1_start = ((wave2_low - first_wave[0]['close'])
                            / first_wave[0]['close'] * 100
                            if first_wave[0]['close'] > 0 else None)

    # 放量上涨阶段均量：成交额超过整个上涨期均值1.5倍的交易日
    first_wave_amounts = [r['amount'] for r in first_wave]
    avg_all = sum(first_wave_amounts) / len(first_wave_amounts)
    boom_days = [a for a in first_wave_amounts if a > avg_all * 1.5]
    boom_avg = sum(boom_days) / len(boom_days) if boom_days else avg_all

    # 回调段是否有效跌破MA30（允许10%误差）
    adjustment_ma30 = ma30_list[-len(adjustment):]
    broke_ma30 = any(
        adjustment[i]['close'] < adjustment_ma30[i] * MA30_BREAK_TOLERANCE
        for i in range(len(adjustment))
    )

    # 调整期均量 / 放量上涨阶段均量
    adjust_avg = sum(r['amount'] for r in adjustment) / len(adjustment)
    adjust_ratio = adjust_avg / boom_avg if boom_avg > 0 else None

    ctx.update({
        'wave_ok': True,
        'first_wave_gain': first_wave_gain,
        'wave2_vs_wave1_start': wave2_vs_wave1_start,
        'broke_ma30': broke_ma30,
        'adjust_ratio': adjust_ratio,
        # 浪形点位（供 K 线图叠加红色浪形图层）：一浪起 → 一浪顶 → 二浪底 → 当前
        'wave_points': [
            {'date': first_wave[0]['trade_date'],
             'price': round(first_wave[0]['close'], 2), 'label': '1浪起'},
            {'date': first_wave[-1]['trade_date'],
             'price': round(first_wave[-1]['close'], 2), 'label': '1浪顶'},
            {'date': min(adjustment, key=lambda r: r['close'])['trade_date'],
             'price': round(min(r['close'] for r in adjustment), 2), 'label': '2浪底'},
            {'date': records[-1]['trade_date'],
             'price': round(records[-1]['close'], 2), 'label': '当前'},
        ],
    })
    return ctx


def analyze_stocks(data):
    stock_data = {}

    for record in data:
        ts_code = record['ts_code']
        if ts_code not in stock_data:
            stock_data[ts_code] = []
        stock_data[ts_code].append({
            'trade_date': record['trade_date'],
            'open': float(record['open'] or 0),
            'close': float(record['close'] or 0),
            'high': float(record['high'] or 0),
            'low': float(record['low'] or 0),
            'amount': float(record['amount'] or 0),
            'short_strength_score': (float(record['short_strength_score'])
                                     if record.get('short_strength_score') is not None else None),
            'total_mv': float(record['total_mv'] or 0) if record['total_mv'] else 0,
            'circ_mv': float(record['circ_mv'] or 0) if record['circ_mv'] else 0
        })

    result = []
    count_total = 0          # 有效数据完整、进入过滤的股票数
    count_data_missing = 0   # 有效交易日不足 MIN_BARS
    cnt_filtered = {}        # 各过滤条件淘汰数（按淘汰原因统计，一只股票可同时计入多个条件）

    for ts_code, records in stock_data.items():
        # 过滤无效数据（close<=0，如停牌日脏数据），避免后续计算除零
        records = [r for r in records if r['close'] > 0]
        if len(records) < MIN_BARS:
            count_data_missing += 1
            continue

        records.sort(key=lambda x: x['trade_date'])
        count_total += 1

        # 二浪结构特征 + 注册式过滤条件
        ctx = build_context(records)
        ok, reasons = apply_filters(ctx)
        if not ok:
            for name in reasons:
                cnt_filtered[name] = cnt_filtered.get(name, 0) + 1
            continue

        latest = ctx['latest']
        result.append({
            'ts_code': ts_code,
            'close': latest['close'],
            'total_mv': ctx['total_mv'],
            'short_strength_score': ctx['short_strength_score'],
            'first_wave_gain': ctx['first_wave_gain'],
            'today_gain': ctx['today_gain'],
            'amount_ratio': ctx['adjust_ratio'],
            'has_trough': ctx['has_recent_trough']
        })

    result.sort(key=lambda x: x['first_wave_gain'], reverse=True)

    # ---------- 漏斗统计 ----------
    print("\n" + "=" * 60)
    print("二浪日线选股策略 · 过滤漏斗")
    print("-" * 40)
    print(f"  股票总数量:                 {len(stock_data)}")
    print(f"  - 有效数据不足{MIN_BARS}日 淘汰:     {count_data_missing}")
    for name, cnt in cnt_filtered.items():
        print(f"  - 过滤[{name}] 淘汰: {cnt}")
    print("-" * 40)
    print(f"  进入过滤股票数:             {count_total}")
    print(f"  最终选出:                   {len(result)}")
    print("=" * 60)

    return result


def main():
    print("=" * 80)
    print("🌊 二浪日线选股策略")
    print("=" * 80)
    print("\n📊 选股逻辑：")
    print(f"  0. 基础门槛：流通市值≥{MIN_CIRC_MV_WAN / 10000:g}亿、有效交易日≥{MIN_BARS}日")
    print(f"  1. 第一波上涨：涨幅≥{MIN_FIRST_WAVE_GAIN:g}%，且1浪起点至1浪顶涨幅>{MIN_FIRST_WAVE_GAIN_STRICT:g}%")
    print(f"  2. 浪形位置：2浪底点高于1浪起点≥{MIN_WAVE2_ABOVE_WAVE1_START:g}%")
    print("  3. 调整阶段：未跌破30日均线（允许10%的误差）")
    print("  4. 量能特征：调整期间成交量较放量上涨阶段萎缩60%以下")
    print(f"  5. 启动信号：今日涨幅≥{MIN_TODAY_GAIN:g}% OR 近3个交易日出现波谷")
    print(f"  6. 市值门槛：流通市值≥{MIN_CIRC_MV_WAN / 10000:g}亿、总市值≥{MIN_TOTAL_MV_WAN / 10000:g}亿")
    print(f"  7. 流动性：成交额超过{MIN_AMOUNT_YI:g}亿")
    print("=" * 80)

    data = read_stock_data(days=120)

    if not data:
        print("❌ 没有获取到数据，退出程序")
        return

    selected_stocks = analyze_stocks(data)

    print(f"\n✅ 共选出 {len(selected_stocks)} 只满足条件的股票")

    if selected_stocks:
        print("\n" + "=" * 80)
        print(f"🎉 选股完成！")
        print("=" * 80)

        print("\n🔥 精选股票：")
        for i, stock in enumerate(selected_stocks[:20], 1):
            trough_mark = " 📉" if stock.get('has_trough', False) else ""
            sss = stock.get('short_strength_score')
            sss_mark = f" 强弱{sss:.1f}" if sss is not None else ""
            print(f"{i}. {stock['ts_code']}{trough_mark} - 第一波涨{stock['first_wave_gain']:.1f}% 今日涨{stock['today_gain']:.1f}%{sss_mark} 市值{stock['total_mv']/10000:.1f}亿")

        # 选股结果入库（便于回测）
        selection_date = max(r['trade_date'] for r in data)
        record_selected_stocks(
            STRATEGY_NAME,
            [{'ts_code': s['ts_code'], 'selected': 1} for s in selected_stocks],
            selection_date)

    else:
        print("\n" + "=" * 80)
        print("⚠️ 没有满足条件的股票")
        print("=" * 80)
        # 当天无选股结果时清除该策略旧记录，避免页面/回测展示过时结果
        record_selected_stocks(STRATEGY_NAME, [], max(r['trade_date'] for r in data))


if __name__ == "__main__":
    main()

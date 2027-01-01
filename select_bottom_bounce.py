#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
选股策略: 底部反弹选股

选股条件采用 STOCK_FILTERS 注册表方式（参考 find_ma5_shape_similar.py），
新增条件只需追加一个 _filter_xxx 函数与一行注册；apply_filters 统一执行并返回未通过原因。

数据源：stock_daily_t 最近 200 个交易日日线 + stock_daily_basic_info_t 总市值
（按 ts_code + trade_date LEFT JOIN）。
股票范围：沪深 A 股（.SH / .SZ）。

选股条件（需全部满足）：
1. 有效交易日 ≥ 200 日。
2. 最新一个有市值记录的交易日总市值 total_mv ≥ 100 亿（1,000,000 万元）。
3. 近 200 个交易日 最低收盘价 / 最高收盘价 < 50%（下跌空间足够）。
4. 上述最低收盘价出现在最近 30 个交易日内。
5. 最近 2 个交易日中至少 1 天同时满足：
   a. 当日涨幅 > 8%；
   b. 当日成交额 > 前 5 个交易日平均成交额的 2.5 倍；
   c. 当日成交额 > 5 亿元。

选股结果写入 strategy_selected_stock_daily_t 表（便于回测）。
"""

import os
import sys
from datetime import datetime, timedelta

import tushare as ts

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from module_mysql_connection import get_mysql_connection, close_connection
from module_insert_strategy_selected_record import record_selected_stocks

pro = ts.pro_api('228556619d635e28811329f4ecf6c70ae9ab57cc7a4e4d9b3b540ff3')
STRATEGY_NAME='底部反弹选股'



# ---------- 策略常量 ----------
MIN_BARS = 200               # 有效交易日下限（近200个交易日）
MIN_TOTAL_MV_WAN = 1_000_000 # 最新日总市值下限（万元）= 100亿
RANGE_MAX_RATIO = 0.50       # 近200日 最低收盘/最高收盘 上限
RECENT_DAYS = 30             # 最低收盘价须出现在最近N个交易日内
SIGNAL_DAYS = 2              # 启动信号观察窗口（最近N个交易日）
MIN_GAIN_PCT = 8.0           # 信号日单日涨幅下限（%）
AMOUNT_AVG_DAYS = 5          # 平均成交额参考天数（信号日之前N个交易日）
AMOUNT_MULTIPLE = 2.5        # 信号日成交额 / 前N日平均成交额 下限
MIN_AMOUNT_QIAN = 500_000    # 信号日成交额下限（千元）= 5 亿元


# ---------- 工具函数 ----------

def get_target_date():
    now = datetime.now()
    if 0 <= now.hour < 15:
        return (now - timedelta(days=1)).strftime('%Y%m%d')
    return now.strftime('%Y%m%d')


def get_last_n_trade_dates(target_date, n):
    """返回 target_date 前（含）最近 n 个交易日列表，预留日历日缓冲。"""
    end = target_date
    start = (datetime.strptime(target_date, '%Y%m%d')
             - timedelta(days=n * 2 + 10)).strftime('%Y%m%d')
    df = pro.trade_cal(exchange='SSE', start_date=start, end_date=end,
                       fields=['cal_date', 'is_open'])
    if df is None or df.empty:
        return [target_date]
    opens = sorted(df[df['is_open'] == 1]['cal_date'].tolist())
    if len(opens) > n:
        opens = opens[-n:]
    return opens


# ---------- 核心逻辑 ----------

def read_stock_data(start_date, end_date):
    """
    读取 stock_daily_t + stock_daily_basic_info_t 在 [start_date, end_date] 区间，
    LEFT JOIN 按 ts_code + trade_date，获取 open/close/vol/amount/total_mv
    """
    conn = get_mysql_connection()
    if not conn:
        print("❌ 数据库连接失败")
        return []

    query_sql = """
        SELECT
            d.ts_code,
            d.trade_date,
            d.open,
            d.close,
            d.vol,
            d.amount,
            b.total_mv
        FROM stock_daily_t d
        LEFT JOIN stock_daily_basic_info_t b
               ON d.ts_code  = b.ts_code
              AND d.trade_date = b.trade_date
        WHERE d.trade_date >= %s AND d.trade_date <= %s
        ORDER BY d.ts_code, d.trade_date
    """

    try:
        with conn.cursor() as cursor:
            cursor.execute(query_sql, (start_date, end_date))
            results = cursor.fetchall()
        print(f"✅ 成功读取 {len(results)} 条数据 ({start_date} ~ {end_date})")
        return results
    except Exception as e:
        print(f"❌ 查询数据失败: {e}")
        return []
    finally:
        close_connection(conn)


# ---------- 灵活过滤条件（新增条件只需在 STOCK_FILTERS 中追加一行） ----------

def _filter_enough_bars(records):
    """有效交易日不少于200日。"""
    return len(records) >= MIN_BARS


def _filter_total_mv(records):
    """最近一个有市值记录的交易日总市值 > 100亿。"""
    for r in reversed(records):
        if r['total_mv'] > 0:
            return r['total_mv'] >= MIN_TOTAL_MV_WAN
    return False


def _filter_200d_range(records):
    """近200个交易日 最低收盘价/最高收盘价 < 50%（空间足够）。"""
    window = records[-MIN_BARS:]
    closes = [r['close'] for r in window]
    max_close = max(closes)
    if max_close <= 0:
        return False
    return (min(closes) / max_close) < RANGE_MAX_RATIO


def _filter_min_in_recent(records):
    """近200日最低收盘价出现在最近30个交易日内。"""
    window = records[-MIN_BARS:]
    closes = [r['close'] for r in window]
    min_close = min(closes)
    return any(r['close'] == min_close for r in window[-RECENT_DAYS:])


def _filter_recent_signal(records):
    """近2个交易日内至少1天：涨幅>8%、成交额>前5日均额2.5倍、且成交额>5亿。"""
    n = len(records)
    if n < AMOUNT_AVG_DAYS + 1:
        return False
    for i in range(max(n - SIGNAL_DAYS, 1), n):
        prev_close = records[i - 1]['close']
        cur = records[i]
        if prev_close <= 0:
            continue
        gain = (cur['close'] - prev_close) / prev_close * 100
        if gain <= MIN_GAIN_PCT:
            continue
        if cur['amount'] <= MIN_AMOUNT_QIAN:
            continue
        base = [r['amount'] for r in records[i - AMOUNT_AVG_DAYS:i]]
        avg_amount = sum(base) / len(base) if base else 0.0
        if avg_amount <= 0:
            continue
        if cur['amount'] > avg_amount * AMOUNT_MULTIPLE:
            return True
    return False


# 过滤条件注册表：每个条件为 (淘汰原因名称, 函数)；函数入参为该股票记录（按日期升序、已剔除close<=0脏数据），返回 True=通过
STOCK_FILTERS = [
    (f'有效交易日不足{MIN_BARS}日', _filter_enough_bars),
    (f'最新日总市值<{MIN_TOTAL_MV_WAN/10000:.0f}亿', _filter_total_mv),
    (f'近{MIN_BARS}日最低/最高收盘>={RANGE_MAX_RATIO*100:.0f}%', _filter_200d_range),
    (f'最低收盘价不在近{RECENT_DAYS}个交易日内', _filter_min_in_recent),
    (f'近{SIGNAL_DAYS}日无涨幅>{MIN_GAIN_PCT:g}%且成交额>{MIN_AMOUNT_QIAN/100000:g}亿、'
     f'>{AMOUNT_MULTIPLE:g}倍前{AMOUNT_AVG_DAYS}日均额的交易日',
     _filter_recent_signal),
]


def apply_filters(records):
    """依次执行 STOCK_FILTERS 中的全部过滤条件，返回 (是否通过, 未通过的条件名列表)。"""
    reasons = [name for name, fn in STOCK_FILTERS if not fn(records)]
    return (len(reasons) == 0), reasons


def analyze_stocks(data):
    """逐只股票执行底部反弹选股逻辑（STOCK_FILTERS 注册式过滤）"""

    # ---------- 组装 ----------
    stock_data = {}
    for record in data:
        ts_code = record['ts_code']
        if ts_code not in stock_data:
            stock_data[ts_code] = []
        total_mv = record['total_mv']
        stock_data[ts_code].append({
            'trade_date': record['trade_date'],
            'open':       float(record['open'] or 0),
            'close':      float(record['close'] or 0),
            'vol':        float(record['vol'] or 0),
            'amount':     float(record['amount'] or 0),
            'total_mv':   float(total_mv) if total_mv is not None else 0.0,
        })

    result = []
    cnt_not_a = 0       # 非A股
    count_empty = 0     # 清理脏数据后无有效行情
    cnt_filtered = {}   # 各过滤条件淘汰数（一只股票可同时计入多个条件）

    for ts_code, records in stock_data.items():

        # ---------- 非A股过滤 ----------
        if not (ts_code.endswith('.SH') or ts_code.endswith('.SZ')):
            cnt_not_a += 1
            continue

        # 清理停牌等脏数据（close<=0），按日期排序
        records = [r for r in records if r['close'] > 0]
        if not records:
            count_empty += 1
            continue
        records.sort(key=lambda x: x['trade_date'])

        # 注册式过滤：统一执行全部条件，返回未通过原因列表
        ok, reasons = apply_filters(records)
        if not ok:
            for name in reasons:
                cnt_filtered[name] = cnt_filtered.get(name, 0) + 1
            continue

        # ---------- 结果明细 ----------
        all_closes = [r['close'] for r in records]
        win_closes = all_closes[-MIN_BARS:]
        min_close = min(win_closes)
        max_close = max(win_closes)

        latest_mv = 0.0
        for r in reversed(records):
            if r['total_mv'] > 0:
                latest_mv = r['total_mv']
                break

        result.append({
            'ts_code':    ts_code,
            'close':      records[-1]['close'],
            'total_mv':   latest_mv,
            'min_close':  min_close,
            'max_close':  max_close,
            'range_pct':  min_close / max_close * 100 if max_close > 0 else 0,
        })

    # 按市值从大到小排序
    result.sort(key=lambda x: x['total_mv'], reverse=True)

    # ---------- 漏斗统计 ----------
    print("\n" + "=" * 60)
    print("底部反弹选股策略 · 过滤漏斗")
    print("-" * 40)
    print(f"  股票总数量:                 {len(stock_data)}")
    if cnt_not_a:
        print(f"  - 非A股过滤:                {cnt_not_a}")
    if count_empty:
        print(f"  - 无有效行情(close<=0) 淘汰: {count_empty}")
    for name, cnt in cnt_filtered.items():
        print(f"  - 过滤[{name}] 淘汰: {cnt}")
    print("-" * 40)
    print(f"  最终选出:                   {len(result)}")
    print("=" * 60)

    return result


# ---------- 主入口 ----------

def main():
    target_date = get_target_date()

    print("=" * 80)
    print("📊 底部反弹选股策略 (200日深调空间+最低点近30日+近2日放量大涨启动)")
    print("=" * 80)
    print("\n📊 选股逻辑：")
    print(f"  1. 股票范围：沪深A股；有效交易日 ≥ {MIN_BARS}日")
    print(f"  2. 最新日总市值 ≥ {MIN_TOTAL_MV_WAN/10000:.0f}亿")
    print(f"  3. 近{MIN_BARS}个交易日 最低收盘价/最高收盘价 < {RANGE_MAX_RATIO*100:.0f}%")
    print(f"  4. 最低收盘价出现在最近{RECENT_DAYS}个交易日内")
    print(f"  5. 近{SIGNAL_DAYS}日至少1日：涨幅>{MIN_GAIN_PCT:g}%、"
          f"成交额>{MIN_AMOUNT_QIAN/100000:g}亿且>{AMOUNT_MULTIPLE:g}倍前{AMOUNT_AVG_DAYS}日均额")
    print("=" * 80)

    # ---------- 步骤A：获取最近 200 个交易日 ----------
    print(f"\n📅 目标日期: {target_date}")
    trade_dates = get_last_n_trade_dates(target_date, 200)
    start_date = trade_dates[0]
    end_date = trade_dates[-1]
    print(f"   查询区间: {start_date} ~ {end_date}（共{len(trade_dates)}个交易日）")

    # ---------- 步骤B：读取 ----------
    data = read_stock_data(start_date, end_date)
    if not data:
        print("❌ 没有获取到数据，退出程序")
        return

    # ---------- 步骤C：选股 ----------
    selected = analyze_stocks(data)
    print(f"\n✅ 共选出 {len(selected)} 只满足条件的股票")

    if selected:
        print("\n" + "=" * 80)
        print("🎉 选股完成！")
        print("=" * 80)

        print("\n🔥 精选股票（按市值降序，前20只）：")
        for i, s in enumerate(selected[:20], 1):
            print(
                f"{i:>2}. {s['ts_code']:<11} "
                f"收{s['close']:>8.2f} | "
                f"市值{s['total_mv']/10000:>8.1f}亿 | "
                f"200日振幅: 低{s['min_close']:>8.2f}/高{s['max_close']:>8.2f}"
                f"={s['range_pct']:>5.1f}%"
            )

        # 选股结果入库（便于回测）
        record_selected_stocks(
            STRATEGY_NAME,
            [{'ts_code': s['ts_code'], 'selected': 1} for s in selected],
            end_date)
    else:
        print("\n" + "=" * 80)
        print("⚠️ 没有满足条件的股票")
        print("=" * 80)
        # 当天无选股结果时清除该策略旧记录，避免页面/回测展示过时结果
        record_selected_stocks(STRATEGY_NAME, [], end_date)


if __name__ == "__main__":
    main()

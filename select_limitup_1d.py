#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
选股策略: 放量涨停回调选股

读取 stock_daily_t 最近 20 个交易日行情（近 10 日选股窗口 + 大涨日之前 10 日均额所需数据），
用 ts_code + trade_date 关联 stock_daily_basic_info_t 取总市值，用 ts_code 关联 stock_info_t 取股票名称，
选出满足以下条件的股票：
1. 前置条件：A 日（最近交易日）总市值 > 100 亿（1,000,000 万元）。
2. 近 10 个交易日（窗口）内出现一次「放量大涨」，记为 B 日：
   - 涨幅门槛：主板（沪市 60x、深市 00x）> 8%；科创板/创业板（688/689/300/301）> 10%；
   - B 日成交额 > 5 亿（amount 单位千元，×1000 为元）；
   - B 日成交额 ≥ B 日之前（不含当日）10 个交易日平均成交额的 2 倍。
3. B 日之后至少有 3 个交易日，且这些交易日每日涨跌幅绝对值 ≤ 5%。
4. A 日（窗口最后一日）为该股的目标交易日（当天有行情）。

选股结果写入 strategy_selected_stock_daily_t 表（便于回测）。
"""

import argparse
import os
import sys
from datetime import datetime, timedelta

import tushare as ts

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from module_mysql_connection import get_mysql_connection, close_connection
from module_insert_strategy_selected_record import record_selected_stocks

pro = ts.pro_api('228556619d635e28811329f4ecf6c70ae9ab57cc7a4e4d9b3b540ff3')

STRATEGY_NAME='放量涨停回调选股'


# ---------- 策略参数 ----------
WINDOW_DAYS = 10              # 选股窗口：大涨日须落在最近 10 个交易日内
MIN_TOTAL_MV_WAN = 1_000_000  # A日总市值下限（万元）= 100亿
PRIOR_AVG_DAYS = 10           # 大涨日之前用于计算平均成交额的交易日数（不含当日）
READ_DAYS = WINDOW_DAYS + PRIOR_AVG_DAYS   # 数据读取窗口（最近 20 个交易日）
SURGE_PCT_MAIN = 8.0          # 主板大涨日涨幅阈值（%）
SURGE_PCT_GROWTH = 10.0       # 科创板/创业板大涨日涨幅阈值（%）
VOL_MULTIPLE = 2.0            # 大涨日成交额 / 前 10 日均额 下限
MIN_SURGE_AMOUNT_YI = 5.0     # 大涨日成交额下限（亿元，amount 单位千元）
MIN_GAP_DAYS = 3              # 大涨日之后至少的交易日数
MAX_AFTER_ABS_PCT = 5.0       # 大涨日之后单日涨跌幅绝对值上限（%）
MIN_BARS = PRIOR_AVG_DAYS + MIN_GAP_DAYS + 1   # 有效交易日下限（14 日）


# ---------- 工具函数 ----------

def get_target_date():
    now = datetime.now()
    if 0 <= now.hour < 15:
        return (now - timedelta(days=1)).strftime('%Y%m%d')
    return now.strftime('%Y%m%d')


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description='放量涨停回调选股')
    parser.add_argument('--target-date', '--as-of', dest='target_date', default=None,
                        help='选股目标日 YYYYMMDD，缺省取最近交易日')
    return parser.parse_args(argv)


def get_last_n_trade_dates(target_date, n):
    """返回 target_date 前（含）最近 n 个交易日列表。"""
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


def surge_threshold(ts_code):
    """涨幅门槛：科创板（688/689）与创业板（300/301）为 10%，其余（主板）为 8%。"""
    code = str(ts_code).split('.')[0]
    if code.startswith(('688', '689', '300', '301')):
        return SURGE_PCT_GROWTH
    return SURGE_PCT_MAIN


# ---------- 灵活过滤条件（STOCK_FILTERS 注册表，参考 find_ma5_shape_similar.py） ----------
# 过滤函数入参为 build_context(...) 生成的单只股票特征上下文，返回 True=通过。

def build_context(ts_code, stock_name, records, target_date):
    """计算单只股票的「放量大涨 + 其后横盘」特征上下文。records 已按日期升序、剔除 close<=0 脏数据。"""
    ctx = {
        'ts_code': ts_code,
        'stock_name': stock_name,
        'bars': len(records),
        'is_target': bool(records) and records[-1]['trade_date'] == target_date,
        'total_mv': records[-1]['total_mv'] if records else 0.0,
        'a_pct': None,
        'surge_date': None,
        'surge_pct': None,
        'surge_amount': 0.0,
        'vol_ratio': None,
        'after_days': 0,
        'after_max_abs_pct': None,
        'surge_reject': None,
    }
    if not records:
        return ctx

    # 逐日涨跌幅：严格按 (close - pre_close) / pre_close × 100%
    pct_list = []
    for r in records:
        pc = r['pre_close']
        pct_list.append(((r['close'] - pc) / pc * 100) if pc and pc > 0 else None)
    ctx['a_pct'] = pct_list[-1]

    threshold = surge_threshold(ts_code)
    start = max(0, len(records) - WINDOW_DAYS)
    stop = len(records) - MIN_GAP_DAYS   # 大涨日之后至少还要有 MIN_GAP_DAYS 个交易日
    surplus = None                        # 首个候选大涨日的淘汰原因（用于漏斗诊断）

    for idx in range(start, stop):
        pct = pct_list[idx]
        if pct is None or pct <= threshold:
            continue

        amount = records[idx]['amount']
        if amount is None or amount <= 0 or amount * 1000 <= MIN_SURGE_AMOUNT_YI * 1e8:
            surplus = surplus or f'大涨日成交额≤{MIN_SURGE_AMOUNT_YI:g}亿'
            continue

        if idx < PRIOR_AVG_DAYS:
            surplus = surplus or f'大涨日前不足{PRIOR_AVG_DAYS}个交易日'
            continue

        prior_amounts = [r['amount'] or 0 for r in records[idx - PRIOR_AVG_DAYS:idx]]
        avg_prior = sum(prior_amounts) / len(prior_amounts)
        if avg_prior <= 0 or amount < avg_prior * VOL_MULTIPLE:
            surplus = surplus or f'大涨日成交额不足前{PRIOR_AVG_DAYS}日均额{VOL_MULTIPLE:g}倍'
            continue

        after_pcts = pct_list[idx + 1:]
        if any(p is None or abs(p) > MAX_AFTER_ABS_PCT for p in after_pcts):
            surplus = surplus or f'大涨日后有单日涨跌幅>{MAX_AFTER_ABS_PCT:g}%'
            continue

        ctx.update({
            'surge_date': records[idx]['trade_date'],
            'surge_pct': pct,
            'surge_amount': amount,
            'vol_ratio': amount / avg_prior,
            'after_days': len(after_pcts),
            'after_max_abs_pct': max(abs(p) for p in after_pcts) if after_pcts else 0.0,
        })
        break
    else:
        ctx['surge_reject'] = surplus or '窗口内无涨幅达标的大涨日'

    return ctx


def _filter_target_date_and_bars(ctx):
    """A 日有行情（最新记录为目标交易日）且有效交易日 >= MIN_BARS（14日）。"""
    return ctx['is_target'] and ctx['bars'] >= MIN_BARS


def _filter_market_cap(ctx):
    """A 日（最近交易日）总市值 > 100亿（total_mv 单位万元）。"""
    return ctx['total_mv'] > MIN_TOTAL_MV_WAN


def _filter_surge_day(ctx):
    """近 WINDOW_DAYS 日内存在满足「涨幅+成交额绝对额+量比+其后横盘」的大涨日。"""
    return ctx['surge_date'] is not None


# 过滤条件注册表：每个条件为 (淘汰原因名称, 函数)
STOCK_FILTERS = [
    (f'非A日行情或有效交易日不足{MIN_BARS}日', _filter_target_date_and_bars),
    (f'A日总市值<={MIN_TOTAL_MV_WAN / 10000:g}亿', _filter_market_cap),
    (f'近{WINDOW_DAYS}日内无放量大涨日', _filter_surge_day),
]


def apply_filters(ctx):
    """依次执行 STOCK_FILTERS 全部条件，返回 (是否通过, 未通过条件名列表)。"""
    reasons = [name for name, fn in STOCK_FILTERS if not fn(ctx)]
    return (len(reasons) == 0), reasons


# ---------- 核心逻辑 ----------

def read_stock_data(start_date, end_date):
    """
    读取 stock_daily_t + stock_daily_basic_info_t + stock_info_t 在 [start_date, end_date] 区间，
    按 ts_code + trade_date 关联总市值，按 ts_code 关联股票名称，获取 close/pre_close/amount/total_mv
    """
    conn = get_mysql_connection()
    if not conn:
        print("❌ 数据库连接失败")
        return []

    query_sql = """
        SELECT
            d.ts_code,
            d.trade_date,
            d.close,
            d.pre_close,
            d.amount,
            b.total_mv,
            i.stock_name
        FROM stock_daily_t d
        LEFT JOIN stock_daily_basic_info_t b
               ON d.ts_code = b.ts_code
              AND d.trade_date = b.trade_date
        LEFT JOIN stock_info_t i
               ON d.ts_code = i.ts_code COLLATE utf8mb4_unicode_ci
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


def analyze_stocks(data, target_date):
    """逐只股票执行选股逻辑"""

    # ---------- 组装 ----------
    stock_data = {}
    for record in data:
        ts_code = record['ts_code']
        if ts_code not in stock_data:
            stock_data[ts_code] = {
                'records': [],
                'stock_name': record.get('stock_name') or '',
            }
        stock_data[ts_code]['records'].append({
            'trade_date': record['trade_date'],
            'close':      float(record['close']) if record.get('close') is not None else 0.0,
            'pre_close':  float(record['pre_close']) if record.get('pre_close') is not None else 0.0,
            'amount':     float(record['amount']) if record.get('amount') is not None else 0.0,
            'total_mv':   float(record['total_mv']) if record.get('total_mv') is not None else 0.0,
        })

    result = []
    cnt_empty = 0      # 清理停牌等脏数据（close<=0）后无有效行情
    cnt_filtered = {}  # 各过滤条件淘汰数（一只股票可同时计入多个条件）
    cnt_reject = {}    # 大涨日不满足原因分布

    for ts_code, info in stock_data.items():
        records = [r for r in info['records'] if r['close'] > 0]
        if not records:
            cnt_empty += 1
            continue
        records.sort(key=lambda x: x['trade_date'])

        ctx = build_context(ts_code, info['stock_name'], records, target_date)
        ok, reasons = apply_filters(ctx)
        if not ok:
            for name in reasons:
                cnt_filtered[name] = cnt_filtered.get(name, 0) + 1
            if ctx['surge_reject']:
                cnt_reject[ctx['surge_reject']] = cnt_reject.get(ctx['surge_reject'], 0) + 1
            continue

        result.append({
            'ts_code':       ts_code,
            'stock_name':    info['stock_name'],
            'surge_date':    ctx['surge_date'],
            'surge_pct':     ctx['surge_pct'],
            'surge_amount':  ctx['surge_amount'],
            'vol_ratio':     ctx['vol_ratio'],
            'after_days':    ctx['after_days'],
            'total_mv':      ctx['total_mv'],
            'a_pct':         ctx['a_pct'] if ctx['a_pct'] is not None else 0.0,
        })

    # 按大涨日量比从大到小排序
    result.sort(key=lambda x: (x['vol_ratio'], x['surge_pct']), reverse=True)

    # ---------- 漏斗统计 ----------
    print("\n" + "=" * 60)
    print("放量涨停回调选股策略 · 过滤漏斗")
    print("-" * 40)
    print(f"  股票总数量:                      {len(stock_data)}")
    if cnt_empty:
        print(f"  - 无有效行情(close<=0) 淘汰:     {cnt_empty}")
    for name, cnt in cnt_filtered.items():
        print(f"  - 过滤[{name}] 淘汰: {cnt}")
    for name, cnt in cnt_reject.items():
        print(f"    · 大涨日不满足: {name}: {cnt}")
    print("-" * 40)
    print(f"  最终选出: {len(result)}")
    print("=" * 60)

    return result


# ---------- 主入口 ----------

def main():
    args = parse_args()
    target_date = args.target_date or get_target_date()
    if not (len(target_date) == 8 and target_date.isdigit()):
        print(f"⚠️ 目标日期格式不正确: {target_date}")
        return 2

    print("=" * 80)
    print("📊 放量涨停回调选股策略 (市值>100亿 + 放量大涨>8%/10% + 前10日量比≥2 + 之后3日横盘≤5%)")
    print("=" * 80)
    print("\n📊 选股逻辑：")
    print(f"  1. A 日（最近交易日）为该股目标交易日，有效交易日 ≥ {MIN_BARS} 日")
    print(f"  2. A 日总市值 > {MIN_TOTAL_MV_WAN / 10000:g}亿")
    print(f"  3. 近{WINDOW_DAYS}日出现大涨日 B：主板涨幅>{SURGE_PCT_MAIN:g}%，"
          f"科创板/创业板>{SURGE_PCT_GROWTH:g}%")
    print(f"  4. B 日成交额>{MIN_SURGE_AMOUNT_YI:g}亿，且≥前{PRIOR_AVG_DAYS}日均额{VOL_MULTIPLE:g}倍")
    print(f"  5. B 日之后至少{MIN_GAP_DAYS}个交易日，且每日涨跌幅绝对值≤{MAX_AFTER_ABS_PCT:g}%")
    print("=" * 80)

    # ---------- 步骤A：获取最近 READ_DAYS 个交易日 ----------
    print(f"\n📅 目标日期: {target_date}")
    trade_dates = get_last_n_trade_dates(target_date, READ_DAYS)
    start_date, end_date = trade_dates[0], trade_dates[-1]
    print(f"   查询区间: {start_date} ~ {end_date}（共{len(trade_dates)}个交易日）")

    # ---------- 步骤B：读取 ----------
    data = read_stock_data(start_date, end_date)
    if not data:
        print("❌ 没有获取到数据，退出程序")
        return

    # ---------- 步骤C：选股 ----------
    selected_stocks = analyze_stocks(data, target_date)
    print(f"\n✅ 共选出 {len(selected_stocks)} 只满足条件的股票")

    if not selected_stocks:
        print("\n" + "=" * 80)
        print("⚠️ 没有满足条件的股票")
        print("=" * 80)
        # 当天无选股结果时清除该策略旧记录，避免页面/回测展示过时结果
        record_selected_stocks(STRATEGY_NAME, [], end_date)
        return

    print("\n" + "=" * 80)
    print("🎉 选股完成！")
    print("=" * 80)

    print("\n🔥 精选股票（按大涨日量比降序，前20只）：")
    for i, s in enumerate(selected_stocks[:20], 1):
        print(
            f"{i:>2}. {s['ts_code']:<11} {s['stock_name']:<8} "
            f"B日{s['surge_date']}({s['surge_pct']:>6.2f}%) | "
            f"量比{s['vol_ratio']:>5.2f} | "
            f"成交额{s['surge_amount']*1000/1e8:>6.2f}亿 | "
            f"市值{s['total_mv']/10000:>8.1f}亿 | "
            f"A日{s['a_pct']:>6.2f}%"
        )

    # 选股结果入库（便于回测）
    record_selected_stocks(
        STRATEGY_NAME,
        [{'ts_code': s['ts_code'], 'selected': 1} for s in selected_stocks],
        end_date)


if __name__ == "__main__":
    main()

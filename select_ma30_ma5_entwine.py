#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
选股策略: MA30/MA5 缠绕突破选股

识别「MA30 缓慢上行 + MA5 长期贴缠绕在 MA30 附近 + 近 3 日内 MA5 上穿 MA30」的个股。
选股条件（复合信号需全部满足）：
  C1 总市值门槛      —— 最近一个交易日总市值 ≥ 100 亿
  C2 有效交易日      —— 有效交易日 ≥ 30 日（保证 MA30 可用）
  C3 MA30 缓步上行   —— 最近 10 个交易日 MA30 斜率大于 0 度且小于 10 度
                        （角度口径与 K 线「测斜率」一致：tanθ = 日均涨跌幅%）
  C4 MA5 贴缠绕      —— 最近 30 个交易日 MA5 偏离 MA30 始终在 -5% ~ +5% 之间
  C5 MA5 上穿 MA30   —— 最近 3 个交易日内出现 MA5 由下向上穿越 MA30

全部条件以 STOCK_FILTERS 注册表实现，新增条件只需追加一行注册。

选股结果写入 strategy_selected_stock_daily_t 表（便于回测，取 Top N）。
"""

import math
import os
import sys
from datetime import datetime, timedelta

import pandas as pd
import tushare as ts

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from module_mysql_connection import get_mysql_connection, close_connection
from module_insert_strategy_selected_record import record_selected_stocks

pro = ts.pro_api('228556619d635e28811329f4ecf6c70ae9ab57cc7a4e4d9b3b540ff3')

STRATEGY_NAME = 'MA30MA5缠绕选股'

# ---------- 策略参数 ----------
LOOKBACK_DAYS = 45         # 数据读取窗口（30 日偏离统计 + 10 日斜率，MA 直接取库内字段无需预热）
MIN_BARS = 30              # 最少有效交易日

# C3 MA30 斜率角度
C3_SLOPE_DAYS = 10         # 斜率统计的交易日数
C3_DEG_MIN = 0.0           # 角度下限（不含）
C3_DEG_MAX = 10.0          # 角度上限（不含）
# C4 MA5 偏离 MA30
C4_DEV_DAYS = 30           # 偏离统计窗口
C4_DEV_MIN = -0.05         # 偏离下限 -5%
C4_DEV_MAX = 0.05          # 偏离上限 +5%
# C5 上穿
C5_CROSS_DAYS = 3          # 最近 N 个交易日内出现上穿

# 基础门槛
MIN_MARKET_CAP_WAN = 1_000_000   # 总市值下限（万元）= 100 亿
TOP_N = 50


# ---------- 特征计算 ----------

def compute_features(records):
    """对单只股票的 records（按日期升序 list[dict]）计算 C3/C4/C5 特征。

    返回最新一日的特征 dict：ma5、ma30、角度、最大偏离、上穿距今交易日数等。
    """
    df = pd.DataFrame(records)
    df = df.sort_values('trade_date').reset_index(drop=True)
    # MA5/MA30 直接使用 stock_daily_t 中已计算好的字段，无需自行预热
    df['dev'] = df['ma5'] / df['ma30'] - 1          # MA5 相对 MA30 偏离率

    last = df.iloc[-1]

    # C3：MA30 近 10 个交易日斜率角度（tanθ = 日均涨跌幅%）
    angle = None
    if len(df) >= 30 + C3_SLOPE_DAYS:
        v_end = df['ma30'].iloc[-1]
        v_start = df['ma30'].iloc[-1 - C3_SLOPE_DAYS]
        if pd.notna(v_end) and pd.notna(v_start) and v_start > 0:
            angle = math.degrees(math.atan((v_end / v_start - 1) * 100 / C3_SLOPE_DAYS))

    # C4：近 30 个「有效」交易日偏离范围（MA30 预热期为空值，需先剔除再取尾 30 日）
    dev_max = dev_min = None
    seg = df['dev'].dropna()
    if len(seg) >= C4_DEV_DAYS:
        seg = seg.iloc[-C4_DEV_DAYS:]
        dev_max, dev_min = float(seg.max()), float(seg.min())

    # C5：最近 3 个交易日内 MA5 上穿 MA30（前一日不大于、当日大于）
    cross_ago = None
    for i in range(len(df) - 1, len(df) - 1 - C5_CROSS_DAYS, -1):
        if i < 1:
            break
        m5, m30 = df['ma5'].iloc[i], df['ma30'].iloc[i]
        p5, p30 = df['ma5'].iloc[i - 1], df['ma30'].iloc[i - 1]
        if pd.isna(m5) or pd.isna(m30) or pd.isna(p5) or pd.isna(p30):
            continue
        if p5 <= p30 and m5 > m30:
            cross_ago = len(df) - 1 - i
            break

    return {
        'ma5': float(last['ma5']) if pd.notna(last['ma5']) else None,
        'ma30': float(last['ma30']) if pd.notna(last['ma30']) else None,
        'dev': float(last['dev']) if pd.notna(last['dev']) else None,
        'ma30_angle': angle,
        'dev_max': dev_max,
        'dev_min': dev_min,
        'cross_ago': cross_ago,
    }


# ---------- 上下文 & 过滤条件（STOCK_FILTERS 注册表） ----------

def build_context(code, records):
    """计算单只股票的上下文（最新行情 + 特征）。"""
    latest = records[-1]
    feat = compute_features(records)
    return {
        'ts_code': code,
        'bars': len(records),
        'total_mv': latest.get('total_mv'),
        'close': latest.get('close'),
        'pct_chg': latest.get('pct_chg'),
        **feat,
    }


def _filter_a_share(ctx):
    """仅保留沪深A股（.SH/.SZ），剔除北交所等。"""
    code = ctx['ts_code'] or ''
    return code.endswith('.SH') or code.endswith('.SZ')


def _filter_min_market_cap(ctx):
    """最近一个交易日总市值 ≥ 100 亿（total_mv 单位万元）。"""
    mv = ctx['total_mv']
    return mv is not None and mv >= MIN_MARKET_CAP_WAN


def _filter_enough_bars(ctx):
    """有效交易日 ≥ 30 日（保证 MA30 可用）。"""
    return ctx['bars'] >= MIN_BARS


def _filter_ma30_slope(ctx):
    """最近 10 个交易日 MA30 斜率角度 > 0 度且 < 10 度。"""
    a = ctx['ma30_angle']
    return a is not None and C3_DEG_MIN < a < C3_DEG_MAX


def _filter_ma5_dev(ctx):
    """最近 30 个交易日 MA5 偏离 MA30 全程在 -5% ~ +5% 之间。"""
    if ctx['dev_max'] is None or ctx['dev_min'] is None:
        return False
    return ctx['dev_min'] >= C4_DEV_MIN and ctx['dev_max'] <= C4_DEV_MAX


def _filter_ma5_cross(ctx):
    """最近 3 个交易日内 MA5 从 MA30 下方上穿到上方。"""
    return ctx['cross_ago'] is not None


# 过滤条件注册表：每个条件为 (淘汰原因名称, 函数)
STOCK_FILTERS = [
    ('非沪深A股', _filter_a_share),
    (f'最新日总市值<{MIN_MARKET_CAP_WAN / 10000:.0f}亿', _filter_min_market_cap),
    (f'有效交易日不足{MIN_BARS}日', _filter_enough_bars),
    (f'MA30斜率不在({C3_DEG_MIN:g}°,{C3_DEG_MAX:g}°)', _filter_ma30_slope),
    (f'MA5偏离MA30超出{abs(C4_DEV_MIN) * 100:.0f}%', _filter_ma5_dev),
    (f'最近{C5_CROSS_DAYS}日无MA5上穿MA30', _filter_ma5_cross),
]


def apply_filters(ctx):
    """依次执行 STOCK_FILTERS 全部条件，返回 (是否通过, 未通过条件名列表)。"""
    reasons = [name for name, fn in STOCK_FILTERS if not fn(ctx)]
    return (len(reasons) == 0), reasons


# ---------- 工具函数 ----------

def get_target_date():
    now = datetime.now()
    if 0 <= now.hour < 15:
        return (now - timedelta(days=1)).strftime('%Y%m%d')
    return now.strftime('%Y%m%d')


def get_last_n_trade_dates(target_date, n):
    end = target_date
    start = (datetime.strptime(target_date, '%Y%m%d')
             - timedelta(days=n * 2 + 15)).strftime('%Y%m%d')
    df = pro.trade_cal(exchange='SSE', start_date=start, end_date=end,
                       fields=['cal_date', 'is_open'])
    if df is None or df.empty:
        return [target_date]
    opens = sorted(df[df['is_open'] == 1]['cal_date'].tolist())
    return opens[-n:] if len(opens) > n else opens


# ---------- 数据读取 ----------

def read_stock_data(start_date, end_date):
    """读取 stock_daily_t 全市场 [start, end]，LEFT JOIN basic 取 total_mv。"""
    conn = get_mysql_connection()
    if not conn:
        print("❌ 数据库连接失败")
        return []
    query_sql = """
        SELECT d.ts_code, d.trade_date, d.close, d.pct_chg, d.open, d.high, d.low, d.vol,
               d.ma5, d.ma30, b.total_mv
        FROM stock_daily_t d
        LEFT JOIN stock_daily_basic_info_t b
               ON d.ts_code = b.ts_code AND d.trade_date = b.trade_date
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


# ---------- 核心选股逻辑（供 main 与 backtest_scanner 扫描模式共用） ----------

def attach_stock_names(rows):
    """为入选股票补齐股票名称（stock_info_t 与日线表 collation 不一致，单独查询）。"""
    codes = [r['ts_code'] for r in rows if not r.get('stock_name')]
    if not codes:
        return
    conn = get_mysql_connection()
    if not conn:
        return
    try:
        with conn.cursor() as cur:
            ph = ','.join(['%s'] * len(codes))
            cur.execute(f"SELECT ts_code, stock_name FROM stock_info_t "
                        f"WHERE ts_code IN ({ph})", tuple(codes))
            names = {r['ts_code']: r['stock_name'] for r in (cur.fetchall() or [])}
        for r in rows:
            if not r.get('stock_name'):
                r['stock_name'] = names.get(r['ts_code'], '')
    finally:
        close_connection(conn)

def analyze_stocks(data):
    """对全市场日线数据执行 MA30/MA5 缠绕突破选股。

    data 为 list[dict]，每行含 ts_code, trade_date, close, pct_chg, total_mv。
    返回 (入选股票 list, 最新交易日, 股票总数, 最新日停牌数, 各条件淘汰统计)。
    """
    stock_data = {}
    for r in data:
        rec = {
            'ts_code': r['ts_code'],
            'trade_date': r['trade_date'],
            'close': float(r['close']) if r['close'] is not None else None,
            'pct_chg': (float(r['pct_chg']) if r.get('pct_chg') is not None else None),
            'ma5': float(r['ma5']) if r.get('ma5') is not None else None,
            'ma30': float(r['ma30']) if r.get('ma30') is not None else None,
            'total_mv': float(r['total_mv']) if r.get('total_mv') is not None else None,
        }
        stock_data.setdefault(r['ts_code'], {
            'records': [],
            'stock_name': r.get('stock_name') or '',
        })
        stock_data[r['ts_code']]['records'].append(rec)
        if not stock_data[r['ts_code']]['stock_name'] and r.get('stock_name'):
            stock_data[r['ts_code']]['stock_name'] = r['stock_name']

    latest_date = max(r['trade_date'] for r in data) if data else None
    cnt_no_latest = 0
    cnt_filter = {name: 0 for name, _ in STOCK_FILTERS}
    result = []

    for code, info in stock_data.items():
        recs = info['records']
        # 最新交易日无行情（停牌等）不参与
        if not recs or recs[-1]['trade_date'] != latest_date:
            cnt_no_latest += 1
            continue
        # 剔除 close<=0 脏数据
        recs = [r for r in recs if r['close'] is not None and r['close'] > 0]
        if len(recs) < MIN_BARS:
            cnt_filter[f'有效交易日不足{MIN_BARS}日'] += 1
            continue

        ctx = build_context(code, recs)
        ok, reasons = apply_filters(ctx)
        if not ok:
            for name in reasons:
                cnt_filter[name] += 1
            continue

        result.append({
            'ts_code': code,
            'stock_name': info['stock_name'],
            'close': ctx['close'],
            'pct_chg': ctx['pct_chg'],
            'total_mv': ctx['total_mv'],
            'ma5': ctx['ma5'],
            'ma30': ctx['ma30'],
            'dev': ctx['dev'],
            'ma30_angle': ctx['ma30_angle'],
            'cross_ago': ctx['cross_ago'],
            'hit_features': '、'.join(['C1', 'C2', 'C3', 'C4', 'C5']),
        })

    # 排序：上穿越近越靠前；同一天上穿的，MA5 偏离 MA30 越小（贴得越紧）越靠前
    result.sort(key=lambda x: (x['cross_ago'],
                               abs(x['dev']) if x['dev'] is not None else 999))
    return result, latest_date, len(stock_data), cnt_no_latest, cnt_filter


def analyze_for_backtest(records, target_date=None):
    """回测扫描入口：复用 analyze_stocks 的全部过滤条件，只返回 ts_code/stock_name。

    records 为回测切片 list[dict]（trade_date 为字符串），口径与实盘一致；
    切片内 MA5/MA30 由扫描器自算，需 ~60 根 bar 预热才有 30 个有效偏离值。
    """
    if not records:
        return []
    result, _latest_date, _total, _cnt_no_latest, _cnt_filter = analyze_stocks(records)
    return [{'ts_code': r['ts_code'], 'stock_name': r.get('stock_name') or ''}
            for r in result]


# ---------- 主流程 ----------

def main():
    target_date = get_target_date()
    print("=" * 80)
    print(f"🔀 MA30/MA5 缠绕突破选股 — 目标日期 {target_date}")
    print(f"   条件：市值≥{MIN_MARKET_CAP_WAN / 10000:.0f}亿 | 交易日≥{MIN_BARS}"
          f" | MA30近{C3_SLOPE_DAYS}日斜率({C3_DEG_MIN:g}°,{C3_DEG_MAX:g}°)"
          f" | 近{C4_DEV_DAYS}日MA5偏离MA30∈[{C4_DEV_MIN * 100:.0f}%,{C4_DEV_MAX * 100:.0f}%]"
          f" | 近{C5_CROSS_DAYS}日MA5上穿MA30")
    print("=" * 80)

    trade_dates = get_last_n_trade_dates(target_date, LOOKBACK_DAYS)
    data = read_stock_data(trade_dates[0], trade_dates[-1])
    if not data:
        print("❌ 未获取到数据，退出")
        return

    result, latest_date, total, cnt_no_latest, cnt_filter = analyze_stocks(data)

    # ---------- 漏斗 ----------
    print("\n" + "=" * 72)
    print(f"  股票总数: {total}")
    print(f"  - 最新日停牌无数据: {cnt_no_latest}")
    for name, cnt in cnt_filter.items():
        print(f"  - 过滤[{name}]: {cnt}")
    print("-" * 72)
    print(f"  入选: {len(result)}（按上穿日期由近到远）")
    print("=" * 72)

    if not result:
        print("⚠️ 无符合 MA30/MA5 缠绕突破的股票")
        return

    # 选股结果入库（便于回测，取 Top N）
    attach_stock_names(result[:TOP_N])
    record_selected_stocks(
        STRATEGY_NAME,
        [{'ts_code': s['ts_code'], 'selected': 1} for s in result[:TOP_N]],
        latest_date)

    print(f"\n🔥 MA30/MA5 缠绕突破前{min(TOP_N, len(result))}：")
    for i, s in enumerate(result[:TOP_N], 1):
        pc = f"{s['pct_chg']:.1f}%" if s['pct_chg'] is not None else '-'
        print(f"{i:>2}. {s['ts_code']:<11} {s['stock_name']:<7} "
              f"收{s['close']:.2f}({pc}) MA5={s['ma5']:.2f} MA30={s['ma30']:.2f} "
              f"偏离{s['dev'] * 100:+.2f}% 斜率{s['ma30_angle']:.2f}° "
              f"上穿{s['cross_ago']}日前 市值{s['total_mv'] / 10000:.0f}亿")


if __name__ == '__main__':
    main()
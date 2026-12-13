#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""策略浪形点位：供 K 线图叠加红色浪形图层使用。

复用两个策略脚本的原始识别逻辑，避免口径分叉：
  - 2浪日线选股            select_2wave_daily.build_context 的 wave_points
  - 波浪理论2浪末/3浪初    select_wave23_scanner.analyze 的 P0/T1/T2

统一输出：[{date, price, label}]（date 为 YYYY-MM-DD，按日期升序）
  2浪日线：1浪起 → 1浪顶 → 2浪底 → 当前
  波浪理论：1浪起(P0) → 1浪顶(T1) → 2浪底(T2) [→ 3浪初]
"""

import os
import sys

import pandas as pd

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from module_mysql_connection import get_mysql_connection, close_connection
import select_2wave_daily as w2d
import select_wave23_scanner as w23


def _to_dash(d) -> str:
    s = str(d).strip().replace('/', '-').split(' ')[0]
    digits = s.replace('-', '')
    return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}" if digits.isdigit() and len(digits) == 8 else s


def _latest_date(code: str) -> str:
    conn = get_mysql_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT MAX(trade_date) d FROM stock_daily_t WHERE ts_code = %s", (code,))
            row = cur.fetchone()
            return str(row['d']) if row and row['d'] else ''
    finally:
        close_connection(conn)


def _strategy_of(code: str, end_date: str) -> str:
    """未显式给出策略时，取该股票最近一次入库的策略串。"""
    conn = get_mysql_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT strategy FROM strategy_selected_stock_daily_t
                WHERE ts_code = %s AND selected_date <= %s
                ORDER BY selected_date DESC LIMIT 1
            """, (code, end_date))
            row = cur.fetchone()
            return (row['strategy'] or '') if row else ''
    finally:
        close_connection(conn)


def _load_records(code: str, end_date: str, limit: int = 160):
    """2浪日线策略口径：不复权的原始日线（与 select_2wave_daily 一致）。"""
    conn = get_mysql_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT trade_date, open, high, low, close, amount
                FROM stock_daily_t
                WHERE ts_code = %s AND trade_date <= %s AND close > 0
                ORDER BY trade_date DESC LIMIT %s
            """, (code, end_date, limit))
            rows = list(reversed(cur.fetchall()))
    finally:
        close_connection(conn)
    for r in rows:
        for k in ('open', 'high', 'low', 'close', 'amount'):
            r[k] = float(r[k]) if r[k] is not None else 0.0
        r['total_mv'] = 0.0
        r['circ_mv'] = 0.0
        r['short_strength_score'] = None
    return rows


def _load_kline_df(code: str, end_date: str):
    """波浪理论口径：前复权日线（与 select_wave23_scanner.scan_from_db 一致）。"""
    conn = get_mysql_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT trade_date, open, high, low, close, vol, qfq_adj_factor
                FROM stock_daily_t
                WHERE ts_code = %s AND trade_date <= %s AND close > 0
                ORDER BY trade_date DESC LIMIT %s
            """, (code, end_date, w23.MAX_KLINES))
            rows = list(reversed(cur.fetchall()))
    finally:
        close_connection(conn)
    if len(rows) < 60:
        return None
    df = pd.DataFrame(rows)
    df['date'] = pd.to_datetime(df['trade_date'])
    qfq = pd.to_numeric(df['qfq_adj_factor'], errors='coerce').fillna(1.0)
    for col in ('open', 'high', 'low', 'close'):
        df[col] = pd.to_numeric(df[col], errors='coerce') * qfq
    df['volume'] = pd.to_numeric(df['vol'], errors='coerce')
    df['factor'] = qfq
    df = df[['date', 'open', 'high', 'low', 'close', 'volume', 'factor']].dropna()
    return df if len(df) >= 60 else None


def wave2_daily_points(code: str, end_date: str) -> dict:
    """2浪日线选股的二浪结构点位。"""
    records = _load_records(code, end_date)
    if len(records) < w2d.MIN_BARS:
        return {'points': [], 'phase': 'NO_DATA', 'desc': 'K线数量不足'}
    ctx = w2d.build_context(records)
    pts = ctx.get('wave_points') or []
    return {
        'points': [{'date': _to_dash(p['date']), 'price': p['price'], 'label': p['label']}
                   for p in pts],
        'phase': 'WAVE2' if ctx.get('wave_ok') else 'NO_PATTERN',
        'desc': ('第一波 %.1f%%，回调量比 %s' % (
            ctx['first_wave_gain'], f"{ctx['adjust_ratio']:.2f}"
            if ctx.get('adjust_ratio') is not None else '—')) if ctx.get('wave_ok') else '未识别到二浪结构',
    }


def wave23_points(code: str, end_date: str) -> dict:
    """波浪理论2浪末/3浪初的 P0/T1/T2 点位。"""
    df = _load_kline_df(code, end_date)
    if df is None:
        return {'points': [], 'phase': 'NO_DATA', 'desc': 'K线数量不足'}
    res = w23.analyze(df, name=code)
    detail = res.get('detail') or {}
    # analyze 用前复权价（close×qfq_adj_factor），K 线图展示的是原始价，这里按当日因子还原
    fac = {r['date'].strftime('%Y-%m-%d'): float(r['factor']) for _, r in df.iterrows()}

    def _raw(date_str, price):
        f = fac.get(_to_dash(date_str)) or 1.0
        return round(float(price) / (f if f else 1.0), 2)

    pts = []
    for key, label in (('p0', '1浪起'), ('t1', '1浪顶'), ('t2', '2浪底')):
        dt, price = detail.get(f'{key}_date'), detail.get(key)
        if dt and price is not None:
            pts.append({'date': _to_dash(dt), 'price': _raw(dt, price), 'label': label})
    if res.get('phase') == 'WAVE3_EARLY' and not df.empty:
        last = df.iloc[-1]
        pts.append({'date': last['date'].strftime('%Y-%m-%d'),
                    'price': _raw(last['date'], last['close']), 'label': '3浪初'})
    pts.sort(key=lambda p: p['date'])
    return {
        'points': pts,
        'phase': res.get('phase'),
        'desc': f"回撤 {detail.get('retrace')}，时长比 {detail.get('time_ratio')}"
                if detail.get('retrace') is not None else str(res.get('phase')),
    }


def get_wave_points(code: str, strategy: str = '', end_date: str = '') -> dict:
    """按策略返回浪形点位。

    strategy 为空时回落到该股票最近一次入库的策略串；两者都不涉及浪形策略时返回空点位。
    """
    code = (code or '').strip().upper()
    if not code:
        return {'code': code, 'points': [], 'desc': '缺少股票代码'}
    end_date = (end_date or '').strip() or _latest_date(code)
    if not end_date:
        return {'code': code, 'points': [], 'desc': '无行情数据'}
    strat = (strategy or '').strip() or _strategy_of(code, end_date)
    if '2浪日线' in strat:
        data = wave2_daily_points(code, end_date)
    elif '波浪理论' in strat:
        data = wave23_points(code, end_date)
    else:
        data = {'points': [], 'phase': 'NOT_WAVE_STRATEGY', 'desc': '该股票未命中浪形策略'}
    data.update({'code': code, 'strategy': strat, 'end': end_date})
    return data
#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""策略浪形点位：供 K 线图叠加红色浪形图层使用。

复用策略脚本的原始识别逻辑，避免口径分叉：
  - 2浪日线选股            select_2wave_daily.build_context 的 wave_points

统一输出：[{date, price, label}]（date 为 YYYY-MM-DD，按日期升序）
  2浪日线：1浪起 → 1浪顶 → 2浪底 → 当前
"""

import os
import sys

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from module_mysql_connection import get_mysql_connection, close_connection
import select_2wave_daily as w2d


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
    else:
        data = {'points': [], 'phase': 'NOT_WAVE_STRATEGY', 'desc': '该股票未命中浪形策略'}
    data.update({'code': code, 'strategy': strat, 'end': end_date})
    return data
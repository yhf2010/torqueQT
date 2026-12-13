#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""相似度得分惩罚：目标股票与候选股票在「最近一个交易日」的多空结构对比。

规则（每条命中扣减 5% 相似度得分分，可叠加）：
  1. 目标股票 MA5 > MA30，而候选股票 MA5 < MA30；
  2. 目标股票收盘价 > MA30，而候选股票收盘价 < MA30。

口径说明：
  - 「最近一个交易日」取各股票 <= end_date 的最后一个有行情日（end_date 为空时取全库最新日）；
  - ma5 / ma30 / close 均取自 stock_daily_t 同日字段，任一缺失则不触发该条规则；
  - 扣减为相对扣减：最终分 = 基础分 × (1 − 0.05 × 命中条数)。

被 find_ma5_shape_similar.py / find_dtw_vol_price_similar.py /
find_cosine_vol_price_similar.py 共用。
"""

from typing import Dict, Iterable, Optional

from module_mysql_connection import get_mysql_connection, close_connection

PENALTY_PER_RULE = 0.05   # 每条规则扣减比例（5%）


def latest_ma_state(ts_codes: Iterable[str], end_date: Optional[str] = None,
                    batch_size: int = 500) -> Dict[str, Dict[str, Optional[float]]]:
    """批量取各股票 <= end_date 的最近交易日状态。

    返回 {ts_code: {'trade_date': str, 'close': float|None,
                    'ma5': float|None, 'ma30': float|None}}；无数据的股票不返回。
    """
    codes = [c for c in dict.fromkeys(ts_codes) if c]
    out: Dict[str, Dict[str, Optional[float]]] = {}
    if not codes:
        return out
    conn = get_mysql_connection()
    if not conn:
        return out
    try:
        with conn.cursor() as cur:
            for i in range(0, len(codes), batch_size):
                chunk = codes[i:i + batch_size]
                ph = ','.join(['%s'] * len(chunk))
                if end_date:
                    sql = (
                        "SELECT d.ts_code, d.trade_date, d.close, d.ma5, d.ma30 "
                        "FROM stock_daily_t d "
                        "JOIN (SELECT ts_code, MAX(trade_date) AS md FROM stock_daily_t "
                        "      WHERE trade_date <= %s AND ts_code IN (" + ph + ") "
                        "      GROUP BY ts_code) m "
                        "  ON d.ts_code = m.ts_code AND d.trade_date = m.md"
                    )
                    params = [end_date] + chunk
                else:
                    sql = (
                        "SELECT d.ts_code, d.trade_date, d.close, d.ma5, d.ma30 "
                        "FROM stock_daily_t d "
                        "JOIN (SELECT ts_code, MAX(trade_date) AS md FROM stock_daily_t "
                        "      WHERE ts_code IN (" + ph + ") GROUP BY ts_code) m "
                        "  ON d.ts_code = m.ts_code AND d.trade_date = m.md"
                    )
                    params = chunk
                cur.execute(sql, params)
                for r in cur.fetchall():
                    out[r['ts_code']] = {
                        'trade_date': str(r['trade_date']),
                        'close': float(r['close']) if r['close'] is not None else None,
                        'ma5': float(r['ma5']) if r['ma5'] is not None else None,
                        'ma30': float(r['ma30']) if r['ma30'] is not None else None,
                    }
    finally:
        close_connection(conn)
    return out


def structure_penalty(tgt: Optional[dict], cand: Optional[dict]) -> float:
    """按两条结构规则计算扣减比例（0 / 0.05 / 0.10）。"""
    if not tgt or not cand:
        return 0.0
    penalty = 0.0
    if (None not in (tgt.get('ma5'), tgt.get('ma30'),
                     cand.get('ma5'), cand.get('ma30'))
            and tgt['ma5'] > tgt['ma30'] and cand['ma5'] < cand['ma30']):
        penalty += PENALTY_PER_RULE
    if (None not in (tgt.get('close'), tgt.get('ma30'),
                     cand.get('close'), cand.get('ma30'))
            and tgt['close'] > tgt['ma30'] and cand['close'] < cand['ma30']):
        penalty += PENALTY_PER_RULE
    return round(penalty, 4)


def structure_penalty_map(target_code: str, ts_codes: Iterable[str],
                          end_date: Optional[str] = None) -> Dict[str, float]:
    """返回 {候选代码: 扣减比例}（目标股票自身不在结果中）。"""
    codes = [c for c in dict.fromkeys(ts_codes) if c and c != target_code]
    states = latest_ma_state([target_code] + codes, end_date)
    tgt = states.get(target_code)
    return {c: structure_penalty(tgt, states.get(c)) for c in codes}
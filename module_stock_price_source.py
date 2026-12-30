#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
回测行情取数模块：数据库优先 + stock_history_data CSV 补齐。

优先级说明：
  1. stock_daily_t 中已有的收盘价优先（数据表口径，含最新交易日）；
  2. 数据库缺失的日期，用 stock_history_data/stock_data_train_{yyyyMM}.csv 补齐
     （2016 年以来全历史日线，按月份懒加载并缓存，未部署该目录时自动退化为纯数据库）。

对外接口：
  TrainCsvCache                  CSV 缓存（按月份加载，单月一次 groupby）
  fetch_base_close(cursor, cache, ts_code, trade_date)       T 日收盘价
  fetch_future_closes(cursor, cache, ts_code, trade_date)    T 日之后收盘价序列（升序）
"""

import os

import numpy as np
import pandas as pd

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TRAIN_DIR = os.path.join(BASE_DIR, 'stock_history_data')

# 未来窗口最多跨 3 个月（20 个交易日 < 1 个月，留足跨月与长假余量）
MAX_MONTHS_AHEAD = 3


class TrainCsvCache:
    """stock_history_data 月度 CSV 的懒加载缓存。

    内存结构：{yyyyMM: {ts_code: (dates:int64[], closes:float64[])}}，
    只加载本次回测实际涉及的月份，单月约 4~6 万个交易日记录。
    """

    def __init__(self, data_dir=TRAIN_DIR):
        self.data_dir = data_dir
        self._months = {}
        self.available = os.path.isdir(data_dir)

    def _load_month(self, ym):
        if ym in self._months:
            return self._months[ym]
        data = {}
        path = os.path.join(self.data_dir, 'stock_data_train_%s.csv' % ym)
        if os.path.isfile(path):
            df = pd.read_csv(
                path, encoding='utf-8-sig', usecols=['股票代码', '日期', '收盘价'],
                dtype={'股票代码': str, '日期': 'int64', '收盘价': float})
            df = df[df['收盘价'] > 0]
            for code, g in df.groupby('股票代码', sort=False):
                g = g.sort_values('日期')
                data[code] = (g['日期'].to_numpy(), g['收盘价'].to_numpy())
        self._months[ym] = data
        return data

    @staticmethod
    def _month_keys(date_int, n):
        """从 date_int(YYYYMMDD) 起连续 n 个自然月（'yyyyMM'）。"""
        y, m = date_int // 10000, date_int // 100 % 100
        keys = []
        for _ in range(n):
            keys.append('%04d%02d' % (y, m))
            m += 1
            if m > 12:
                m, y = 1, y + 1
        return keys

    def base_close(self, ts_code, trade_date):
        """CSV 中该交易日的收盘价；没有则返回 None。"""
        trade_date = int(trade_date)
        for ym in self._month_keys(trade_date, 1):
            arr = self._load_month(ym).get(ts_code)
            if arr is None:
                continue
            dates, closes = arr
            pos = dates.searchsorted(trade_date)
            if pos < len(dates) and dates[pos] == trade_date:
                return float(closes[pos])
        return None

    def future_closes(self, ts_code, trade_date, months=MAX_MONTHS_AHEAD):
        """CSV 中 T 日之后的收盘价，返回 {交易日(YYYYMMDD): 收盘价}。"""
        trade_date = int(trade_date)
        out = {}
        for ym in self._month_keys(trade_date, months):
            arr = self._load_month(ym).get(ts_code)
            if arr is None:
                continue
            dates, closes = arr
            for d, c in zip(dates[dates > trade_date], closes[dates > trade_date]):
                out[int(d)] = float(c)
        return out


def fetch_base_close(cursor, cache, ts_code, trade_date):
    """T 日收盘价：stock_daily_t 优先，缺失时用 stock_history_data 补齐。"""
    cursor.execute(
        "SELECT close FROM stock_daily_t WHERE ts_code=%s AND trade_date=%s",
        (ts_code, trade_date))
    row = cursor.fetchone()
    if row and row['close'] and float(row['close']) > 0:
        return float(row['close'])
    return cache.base_close(ts_code, trade_date)


def fetch_future_closes(cursor, cache, ts_code, trade_date, need=20):
    """T 日之后收盘价序列（按交易日升序）。

    数据库与 CSV 按日期合并：同一天两边都有时以 stock_daily_t 为准，
    CSV 用于补齐数据库未覆盖的日期（数据库只有近期数据）。
    由调用方按 10 / 20 日窗口截取。
    """
    cursor.execute("""
        SELECT trade_date, close FROM stock_daily_t
        WHERE ts_code=%s AND trade_date>%s AND close>0
        ORDER BY trade_date ASC
    """, (ts_code, trade_date))
    db_rows = {int(r['trade_date']): float(r['close']) for r in cursor.fetchall()}

    merged = cache.future_closes(ts_code, trade_date)
    merged.update(db_rows)      # 数据库优先
    if len(merged) < need:
        # 长期停牌等极端情况：3 个月内凑不满窗口时，扩展到 12 个月再合并一次
        merged.update(cache.future_closes(ts_code, trade_date, months=12))
        merged.update(db_rows)
    return [merged[d] for d in sorted(merged)]


# ----------------------------------------------------------------------
# 组合回测用：一次性加载「多只股票 × 区间」的开盘/收盘价面板
# ----------------------------------------------------------------------
def load_price_panel(cursor, codes, start_date, end_date, data_dir=None):
    """加载指定股票在区间内的开盘/收盘价，返回 {ts_code: (dates[], opens[], closes[])}。

    数据库优先、CSV 补齐（同一交易日以 stock_daily_t 为准），按日期升序。
    """
    data_dir = data_dir or TRAIN_DIR
    codes = set(codes)
    start_date, end_date = int(start_date), int(end_date)

    # CSV：按区间涉及的月份逐个加载，只保留需要的股票
    frames = []
    y, m = start_date // 10000, start_date // 100 % 100
    end_y, end_m = end_date // 10000, end_date // 100 % 100
    while (y, m) <= (end_y, end_m):
        path = os.path.join(data_dir, 'stock_data_train_%04d%02d.csv' % (y, m))
        if os.path.isfile(path):
            df = pd.read_csv(
                path, encoding='utf-8-sig',
                usecols=['股票代码', '日期', '开盘价', '收盘价'],
                dtype={'股票代码': str, '日期': 'int64', '开盘价': float, '收盘价': float})
            df = df[df['股票代码'].isin(codes) & (df['日期'] >= start_date)
                    & (df['日期'] <= end_date) & (df['收盘价'] > 0)]
            if not df.empty:
                frames.append(df)
        m += 1
        if m > 12:
            m, y = 1, y + 1

    # {(code, date): (open, close)}
    panel = {}
    if frames:
        all_df = pd.concat(frames, ignore_index=True)
        for code, d, o, c in zip(all_df['股票代码'], all_df['日期'],
                                 all_df['开盘价'], all_df['收盘价']):
            panel[(code, int(d))] = (float(o), float(c))

    # 数据库覆盖：数据库优先
    if codes:
        placeholders = ','.join(['%s'] * len(codes))
        cursor.execute(
            "SELECT ts_code, trade_date, open, close FROM stock_daily_t "
            "WHERE trade_date BETWEEN %s AND %s AND ts_code IN (" + placeholders + ") AND close>0",
            [start_date, end_date] + sorted(codes))
        for r in cursor.fetchall():
            panel[(r['ts_code'], int(r['trade_date']))] = (float(r['open']), float(r['close']))

    out = {}
    for (code, d), (o, c) in panel.items():
        out.setdefault(code, []).append((d, o, c))
    return {code: (np.array([x[0] for x in sorted(v)]),
                   np.array([x[1] for x in sorted(v)]),
                   np.array([x[2] for x in sorted(v)]))
            for code, v in out.items()}


def load_index_series(ts_code, start_date, end_date, data_dir=None):
    """从 stock_history_data/index_data_train_*.csv 读取指数收盘价，返回 (dates[], closes[])。"""
    data_dir = data_dir or TRAIN_DIR
    start_date, end_date = int(start_date), int(end_date)
    frames = []
    y, m = start_date // 10000, start_date // 100 % 100
    end_y, end_m = end_date // 10000, end_date // 100 % 100
    while (y, m) <= (end_y, end_m):
        path = os.path.join(data_dir, 'index_data_train_%04d%02d.csv' % (y, m))
        if os.path.isfile(path):
            df = pd.read_csv(path, encoding='utf-8-sig',
                             usecols=['指数代码', '日期', '收盘价'],
                             dtype={'指数代码': str, '日期': 'int64', '收盘价': float})
            df = df[(df['指数代码'] == ts_code) & (df['日期'] >= start_date)
                    & (df['日期'] <= end_date)]
            if not df.empty:
                frames.append(df)
        m += 1
        if m > 12:
            m, y = 1, y + 1
    if not frames:
        return np.array([], dtype='int64'), np.array([], dtype=float)
    all_df = pd.concat(frames, ignore_index=True).sort_values('日期')
    return all_df['日期'].to_numpy(), all_df['收盘价'].to_numpy()

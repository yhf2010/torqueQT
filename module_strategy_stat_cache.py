# -*- coding: utf-8 -*-
"""选股样本涨跌幅统计缓存（strategy_stat 目录 CSV）。

背景：选股结果分析页面需要按「命中日起 N 个交易日」的滑动窗口，对全部累积选股样本
      计算 N 日涨跌幅 / 最大涨幅 / 最大回撤。样本量已达 2 万+，每次都全量取价重算耗时明显。

做法：按窗口天数分文件缓存每只股票每个命中日的统计结果：
      strategy_stat/stat_days<N>.csv
      列：ts_code, selected_date, ret, gain, down, future_days
      - ret/gain/down 单位 %，保留 4 位小数
      - future_days 记录命中后实际取到的交易日数，小于 N 说明当时窗口未走完，
        后续有行情后会自动重算该样本（只重算这一小批）

每次请求：读历史 CSV + 只计算缺失/未走完的样本 → 合并结果；有变化时原子重写 CSV。
统计口径与原先完全一致：
      买入价 = 命中日之后第一个有开盘价的交易日开盘价（停牌顺延）
      ret   = (买入日起第 N 个交易日收盘 / 买入价 - 1) × 100，未满 N 日用最后一个已有收盘
      gain  = (窗口内最高收盘 / 买入价 - 1) × 100
      down  = (窗口内最低收盘 / 命中日收盘 - 1) × 100（最大回撤口径）
"""
import csv
import os
import threading

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STAT_DIR = os.path.join(BASE_DIR, 'strategy_stat')

_LOCK = threading.Lock()
_FIELDS = ['ts_code', 'selected_date', 'ret', 'gain', 'down', 'future_days']


def _stat_path(days):
    return os.path.join(STAT_DIR, 'stat_days%d.csv' % days)


def _load(days):
    """读取缓存：{(ts_code, selected_date): (ret, gain, down, future_days)}。"""
    path = _stat_path(days)
    cache = {}
    if not os.path.exists(path):
        return cache
    try:
        with open(path, newline='', encoding='utf-8') as f:
            for row in csv.DictReader(f):
                try:
                    cache[(row['ts_code'], row['selected_date'])] = (
                        float(row['ret']), float(row['gain']),
                        float(row['down']), int(row['future_days']))
                except (TypeError, ValueError, KeyError):
                    continue
    except OSError:
        return {}
    return cache


def _save(days, cache):
    """原子重写缓存文件。"""
    os.makedirs(STAT_DIR, exist_ok=True)
    path = _stat_path(days)
    tmp = path + '.tmp'
    with open(tmp, 'w', newline='', encoding='utf-8') as f:
        w = csv.writer(f)
        w.writerow(_FIELDS)
        for (code, td), (ret, gain, down, fdays) in cache.items():
            w.writerow([code, td, '%.4f' % ret, '%.4f' % gain, '%.4f' % down, fdays])
    os.replace(tmp, path)


def _load_prices(query_db, codes, start, end):
    """批量取指定股票区间内的收盘/开盘价：({code:{date:close}}, {code:{date:open}})。"""
    price_map, open_map = {}, {}
    for i in range(0, len(codes), 500):
        chunk = codes[i:i + 500]
        ph = ','.join(['%s'] * len(chunk))
        rows = query_db(
            f"SELECT ts_code, trade_date, open, close FROM stock_daily_t "
            f"WHERE ts_code IN ({ph}) AND trade_date>=%s AND trade_date<=%s AND close>0",
            chunk + [start, end]) or []
        for r in rows:
            price_map.setdefault(r['ts_code'], {})[r['trade_date']] = float(r['close'])
            if r['open'] is not None and float(r['open']) > 0:
                open_map.setdefault(r['ts_code'], {})[r['trade_date']] = float(r['open'])
    return price_map, open_map


def get_sample_stats(days, picks, price_end, query_db):
    """返回 {(ts_code, selected_date): (ret, gain, down, future_days)}，只计算缺失/未走完的样本。

    picks：strategy_selected_stock_daily_t 的选股记录（需含 ts_code、selected_date）
    price_end：可用于计算的最晚交易日（最新命中日 + days 个交易日）
    query_db：app.py 中的数据库查询函数

    增量规则：
      - 缺失的样本 → 计算
      - 已有但 future_days<days 且命中日仍在「最近 days 个交易日」内 → 重算（后续行情还能补齐）
      - future_days<days 但命中日早于最近 days 个交易日 → 属于停牌等原因导致窗口无法走满，
        行情不会再新增，直接复用缓存不再重算
    """
    with _LOCK:
        cache = _load(days)
        recent = {r['trade_date'] for r in (query_db(
            "SELECT DISTINCT trade_date FROM stock_daily_t WHERE trade_date<=%s "
            "ORDER BY trade_date DESC LIMIT %s", (price_end, days)) or [])}
        need = set()
        for p in picks:
            key = (p['ts_code'], p['selected_date'])
            m = cache.get(key)
            if m is None or (m[3] < days and p['selected_date'] in recent):
                need.add(key)
        if need:
            codes = sorted({c for c, _ in need})
            start = min(d for _, d in need)
            price_map, open_map = _load_prices(query_db, codes, start, price_end)
            sorted_dates = {c: sorted(d) for c, d in price_map.items()}
            for code, td in need:
                px = price_map.get(code)
                op = open_map.get(code, {})
                dates_of_code = sorted_dates.get(code, ())
                base_close = px.get(td) if px else None
                if not base_close:
                    continue
                buy_date = next((d for d in dates_of_code if d > td and d in op), None)
                if buy_date is None:
                    continue
                future_closes = [px[d] for d in dates_of_code if d >= buy_date][:days]
                if not future_closes:
                    continue
                base_open = op[buy_date]
                end_close = future_closes[days - 1] if len(future_closes) >= days else future_closes[-1]
                cache[(code, td)] = (
                    round((end_close / base_open - 1) * 100, 4),
                    round((max(future_closes) / base_open - 1) * 100, 4),
                    round((min(future_closes) / base_close - 1) * 100, 4),
                    len(future_closes),
                )
            _save(days, cache)
        return cache

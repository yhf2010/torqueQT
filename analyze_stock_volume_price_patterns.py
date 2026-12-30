#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
量价形态统计：从 stock_history_data/*.csv 挖掘「买入后上涨概率较高」的量价形态。

统计口径（避免未来函数）：
  信号日 T 收盘后识别形态 → T+1 开盘价买入（开盘涨停视为买不进，剔除）
  → 分别持有 3/5/10 个交易日，按收盘价卖出计算收益
  上涨概率 = 收益 > 0 的样本占比；另统计「持仓 5 日内最大浮盈 ≥ 5%」的概率

输出：
  /tmp/pv_pattern_stats.json   各形态统计结果
  /tmp/pv_chart_*.png          图表（供 HTML 报告内嵌）
"""

import glob
import json
import os
import time

import numpy as np
import pandas as pd

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, 'stock_history_data')
OUT_JSON = '/tmp/pv_pattern_stats.json'

MIN_HISTORY = 25          # 计算 20 日均量/区间高低点所需的最少历史长度
HOLD_DAYS = (3, 5, 10)


# ----------------------------------------------------------------------
# 1. 读取数据
# ----------------------------------------------------------------------
def load_all():
    files = sorted(glob.glob(os.path.join(DATA_DIR, 'stock_data_train_*.csv')))
    if not files:
        raise SystemExit('未找到 %s/stock_data_train_*.csv' % DATA_DIR)
    frames = []
    for f in files:
        d = pd.read_csv(
            f, encoding='utf-8-sig',
            dtype={'股票代码': 'category', '日期': np.int32,
                   '开盘价': np.float32, '收盘价': np.float32, '最高价': np.float32,
                   '最低价': np.float32, '成交量': np.float32, '成交额': np.float64},
        )
        frames.append(d)
    df = pd.concat(frames, ignore_index=True)
    del frames
    df.columns = ['code', 'date', 'open', 'close', 'high', 'low', 'vol', 'amount']
    df = df[(df['close'] > 0) & (df['open'] > 0) & (df['vol'] > 0)]
    df = df.drop(columns=['amount'])      # 统计只用价量 4 项，省内存
    df.sort_values(['code', 'date'], inplace=True, kind='mergesort')
    return df.reset_index(drop=True)


# ----------------------------------------------------------------------
# 2. 特征与标签
# ----------------------------------------------------------------------
def rolling_mean(x, w):
    out = np.full(len(x), np.nan)
    if len(x) >= w:
        cs = np.concatenate(([0.0], np.cumsum(np.nan_to_num(x, nan=0.0))))
        out[w - 1:] = (cs[w:] - cs[:-w]) / w
    return out


def rolling_max_prev(x, w):
    """前 w 日（不含当日）最大值。"""
    out = np.full(len(x), np.nan)
    if len(x) > w:
        sw = np.lib.stride_tricks.sliding_window_view(x, w)
        out[w:] = sw[:-1].max(axis=1)
    return out


def rolling_min_prev(x, w):
    out = np.full(len(x), np.nan)
    if len(x) > w:
        sw = np.lib.stride_tricks.sliding_window_view(x, w)
        out[w:] = sw[:-1].min(axis=1)
    return out


def shift_arr(x, k, fill=np.nan):
    """按位置平移：k>0 向后（取过去值），k<0 向前（取未来值）。"""
    out = np.full(len(x), fill)
    if k >= 0:
        if len(x) > k:
            out[k:] = x[:len(x) - k]
    else:
        kk = -k
        if len(x) > kk:
            out[:len(x) - kk] = x[kk:]
    return out


def rolling_max_future(x, w):
    """未来 w 日（不含当日）最大值：out[t] = max(x[t+1..t+w])。"""
    out = np.full(len(x), np.nan)
    if len(x) > 1:
        win = min(w + 1, len(x))
        sw = np.lib.stride_tricks.sliding_window_view(x, win)
        out[:len(sw)] = sw[:, 1:].max(axis=1)
    return out


def rolling_min_future(x, w):
    out = np.full(len(x), np.nan)
    if len(x) > 1:
        win = min(w + 1, len(x))
        sw = np.lib.stride_tricks.sliding_window_view(x, win)
        out[:len(sw)] = sw[:, 1:].min(axis=1)
    return out


def build_features(df):
    n = len(df)
    o = df['open'].to_numpy(np.float64)
    h = df['high'].to_numpy(np.float64)
    l = df['low'].to_numpy(np.float64)
    c = df['close'].to_numpy(np.float64)
    v = df['vol'].to_numpy(np.float64)
    codes = df['code'].to_numpy()

    # 分组边界（已按 code 排序）
    uniq, starts = np.unique(codes, return_index=True)
    order = np.argsort(starts)
    starts = starts[order]
    ends = np.append(starts[1:], n)

    cols = ['prev_close', 'ret1', 'ret5_pre', 'ma5c', 'ma20c', 'ma20v', 'vol_ratio',
            'shrink3', 'high20', 'low20', 'amp10', 'entry', 'ret3', 'ret5', 'ret10',
            'maxgain5', 'mindd5', 'buyable']
    arr = {k: np.full(n, np.nan) for k in cols}
    arr['buyable'] = np.zeros(n, dtype=bool)

    for s, e in zip(starts, ends):
        if e - s < MIN_HISTORY + 1:
            continue
        cc, oo, hh, ll, vv = c[s:e], o[s:e], h[s:e], l[s:e], v[s:e]
        m = e - s

        prev_close = shift_arr(cc, 1)
        ret1 = cc / prev_close - 1.0
        ret5_pre = cc / shift_arr(cc, 5) - 1.0
        ma5c = rolling_mean(cc, 5)
        ma20c = rolling_mean(cc, 20)
        ma20v = rolling_mean(vv, 20)
        vol_ratio = vv / ma20v
        shrink3 = rolling_mean(shift_arr(vv, 1), 3) / ma20v      # 前 3 日均量 / 20 日均量
        high20 = rolling_max_prev(hh, 20)
        low20 = rolling_min_prev(ll, 20)
        amp10 = (rolling_max_prev(hh, 10) - rolling_min_prev(ll, 10)) / prev_close

        # 标签：T+1 开盘买入，持有 N 日收盘卖出
        entry = shift_arr(oo, -1)
        buyable = np.zeros(m, dtype=bool)
        if m > 1:
            buyable[:-1] = entry[:-1] < cc[:-1] * 1.095   # 次日开盘涨停视为买不进
        ret = {}
        for hold in HOLD_DAYS:
            exit_px = shift_arr(cc, -hold)
            ret[hold] = exit_px / entry - 1.0
        # 持仓 5 日内的最大浮盈 / 最大回撤（向量化：未来 5 日最高/最低价）
        maxgain5 = rolling_max_future(hh, 5) / entry - 1.0
        mindd5 = rolling_min_future(ll, 5) / entry - 1.0

        vals = {'prev_close': prev_close, 'ret1': ret1, 'ret5_pre': ret5_pre,
                'ma5c': ma5c, 'ma20c': ma20c, 'ma20v': ma20v, 'vol_ratio': vol_ratio,
                'shrink3': shrink3, 'high20': high20, 'low20': low20, 'amp10': amp10,
                'entry': entry, 'ret3': ret[3], 'ret5': ret[5], 'ret10': ret[10],
                'maxgain5': maxgain5, 'mindd5': mindd5}
        for k, val in vals.items():
            arr[k][s:e] = val
        arr['buyable'][s:e] = buyable

    return arr


# ----------------------------------------------------------------------
# 3. 形态定义
# ----------------------------------------------------------------------
def build_patterns(a):
    """返回 {形态名: 布尔掩码}。全部只用 T 日及以前的数据，无未来函数。"""
    c_ok = np.isfinite(a['ma20v']) & np.isfinite(a['high20']) & np.isfinite(a['low20'])

    y = a
    ret1 = y['ret1']
    volr = y['vol_ratio']
    close = y['close']
    ma20c = y['ma20c']
    high20 = y['high20']
    low20 = y['low20']
    pos20 = (close - low20) / np.maximum(high20 - low20, 1e-9)

    p = {}
    # 1) 放量突破 20 日新高：涨幅≥3%、量比≥2、收盘创 20 日新高
    p['放量突破20日新高'] = c_ok & (close > high20) & (ret1 >= 0.03) & (volr >= 2.0)
    # 2) 缩量回踩后放量启动：前 3 日量能萎缩（<0.7×20日均量）、当日量比≥1.8、收阳、站上 MA20
    p['缩量回踩后放量启动'] = c_ok & (y['shrink3'] < 0.7) & (volr >= 1.8) & (ret1 > 0) & (close > ma20c)
    # 3) 低位放量反转：处于 20 日区间下沿 15% 以内、前 5 日跌超 5%、当日涨幅≥3% 且量比≥2
    p['低位放量反转'] = c_ok & (pos20 <= 0.15) & (y['ret5_pre'] <= -0.05) & (ret1 >= 0.03) & (volr >= 2.0)
    # 4) 涨停/大涨放量：当日涨幅≥9.5%、量比≥1.5
    p['涨停放量'] = c_ok & (ret1 >= 0.095) & (volr >= 1.5)
    # 5) 均线金叉放量：MA5 上穿 MA20、量比≥1.5、涨幅≥2%
    ma5_prev = y['ma5c_prev']
    ma20_prev = y['ma20c_prev']
    p['均线金叉放量'] = (c_ok & np.isfinite(ma5_prev) & (ma5_prev <= ma20_prev) &
                          (y['ma5c'] > ma20c) & (volr >= 1.5) & (ret1 >= 0.02))
    # 6) 温和放量二连阳：连续 2 日收阳且量比 1.2~2、累计涨幅 2%~8%、站上 MA20
    p['温和放量二连阳'] = (c_ok & (ret1 > 0) & (y['ret1_prev'] > 0) & (y['ret1_prev'] < 0.07) &
                            (volr >= 1.2) & (volr <= 2.0) & (close > ma20c))
    # 7) 高位缩量新高（对照组）：创 20 日新高但量比 < 0.8
    p['高位缩量新高(对照)'] = c_ok & (close > high20) & (volr < 0.8)
    # 8) 连跌后缩量止跌：前 3 日连跌、当日量比 < 0.7、收阳
    p['连跌后缩量止跌'] = (c_ok & (y['ret1_prev'] < 0) & (y['ret1_prev2'] < 0) & (y['ret1_prev3'] < 0) &
                            (volr < 0.7) & (ret1 > 0))
    return p


def add_helper_arrays(a, df):
    """补充形态判定需要的滞后列（close / 各涨幅的上一天值）。"""
    c = df['close'].to_numpy(np.float64)
    codes = df['code'].to_numpy()
    uniq, starts = np.unique(codes, return_index=True)
    starts = starts[np.argsort(starts)]
    ends = np.append(starts[1:], len(df))
    n = len(df)
    a['close'] = c
    a['ma5c_prev'] = np.full(n, np.nan)
    a['ma20c_prev'] = np.full(n, np.nan)
    a['ret1_prev'] = np.full(n, np.nan)
    a['ret1_prev2'] = np.full(n, np.nan)
    a['ret1_prev3'] = np.full(n, np.nan)
    for s, e in zip(starts, ends):
        a['ma5c_prev'][s:e] = shift_arr(a['ma5c'][s:e], 1)
        a['ma20c_prev'][s:e] = shift_arr(a['ma20c'][s:e], 1)
        a['ret1_prev'][s:e] = shift_arr(a['ret1'][s:e], 1)
        a['ret1_prev2'][s:e] = shift_arr(a['ret1'][s:e], 2)
        a['ret1_prev3'][s:e] = shift_arr(a['ret1'][s:e], 3)
    return a


# ----------------------------------------------------------------------
# 4. 统计
# ----------------------------------------------------------------------
def summarize(mask, a, valid):
    m = mask & valid
    n = int(m.sum())
    out = {'n': n}
    if n == 0:
        return out
    for hold in HOLD_DAYS:
        r = a['ret%d' % hold][m]
        out['win%d' % hold] = float(np.mean(r > 0))
        out['avg%d' % hold] = float(np.mean(r))
        out['med%d' % hold] = float(np.median(r))
    out['p_gain5_5pct'] = float(np.mean(a['maxgain5'][m] >= 0.05))
    out['avg_maxgain5'] = float(np.mean(a['maxgain5'][m]))
    out['med_mindd5'] = float(np.median(a['mindd5'][m]))
    return out


def main():
    t0 = time.time()
    print('读取数据 ...')
    df = load_all()
    print('  行数 %d / 股票 %d / 区间 %d~%d（%.1fs）'
          % (len(df), df['code'].nunique(), df['date'].min(), df['date'].max(), time.time() - t0))

    print('计算特征与标签 ...')
    a = build_features(df)
    a = add_helper_arrays(a, df)
    print('  完成（%.1fs）' % (time.time() - t0))

    valid = (np.isfinite(a['ret10']) & np.isfinite(a['maxgain5']) & a['buyable'])
    patterns = build_patterns(a)

    base = summarize(np.ones(len(df), dtype=bool), a, valid)
    result = {'baseline': base, 'patterns': {}}
    for name, mask in patterns.items():
        result['patterns'][name] = summarize(mask, a, valid)

    # 稳定性：最优 3 个形态按年份看 T+5 上涨概率
    year = (df['date'].to_numpy() // 10000).astype(np.int16)
    ranked = sorted(result['patterns'].items(), key=lambda kv: kv[1].get('win5', 0), reverse=True)
    yearly = {}
    for name, _ in ranked[:3]:
        row = {}
        mm = patterns[name] & valid
        for yy in range(int(year.min()), int(year.max()) + 1):
            sel = mm & (year == yy)
            if sel.sum() >= 30:
                row[int(yy)] = {'n': int(sel.sum()),
                                'win5': float(np.mean(a['ret5'][sel] > 0))}
        yearly[name] = row
    result['yearly'] = yearly
    result['meta'] = {'rows': int(len(df)), 'stocks': int(df['code'].nunique()),
                      'date_range': [int(df['date'].min()), int(df['date'].max())],
                      'baseline_n': int(valid.sum())}

    with open(OUT_JSON, 'w', encoding='utf-8') as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
    print('统计写入 %s（总耗时 %.1fs）' % (OUT_JSON, time.time() - t0))
    for name, st in ranked:
        print('  %-18s n=%-7d win5=%.1f%%  avg5=%+.2f%%  P(浮盈≥5%%)=%.1f%%'
              % (name, st['n'], st['win5'] * 100, st['avg5'] * 100, st['p_gain5_5pct'] * 100))
    print('  基准               n=%-7d win5=%.1f%%  avg5=%+.2f%%  P(浮盈≥5%%)=%.1f%%'
          % (base['n'], base['win5'] * 100, base['avg5'] * 100, base['p_gain5_5pct'] * 100))


if __name__ == '__main__':
    main()

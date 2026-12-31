#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用价格、相对换手率、换手率变化速度计算股票三维 DTW 相似度（本地数据表版）。

数据源：本项目 MySQL（module_mysql_connection）
    stock_daily_t            收盘价
    stock_daily_basic_info_t 换手率（优先 turnover_rate_f 自由流通，回退 turnover_rate）
    stock_info_t             股票名称 / 代码解析

用法：
    # 用股票名称，日期支持 2026-01-05 与 20260105 两种写法
    python find_DTW_similar.py 平安银行 20260105 20260331
    # 用代码（可省略交易所后缀，自动补 .SZ/.SH/.BJ）
    python find_DTW_similar.py 000001.SZ 20260105 20260331 --top 30
    # 输出全量排名 CSV
    python find_DTW_similar.py 600519 20260105 20260331 --output similar.csv

算法（与原始版本一致，未改动）：
    1. p = Z-score(log(收盘价))。
    2. q_t = 换手率_t / (此前 L 个观测值的换手率中位数 + epsilon)，
       v = Z-score(log(q_t + epsilon))。
    3. g = Z-score(log(换手率_t + epsilon)
                   - log(换手率_{t-1} + epsilon))。
    4. 在每只股票的比较区间内，分别对三个特征标准化；零方差特征置 0。
    5. 共用一条 DTW 路径；局部距离是三个特征的加权平方差，默认权重
       (0.60, 0.25, 0.15)。每一步允许 (1,1)、(1,0)、(0,1)，并限制
       |i-j| <= window。
    6. 动态规划最小化累计成本；距离 = sqrt(累计成本 / 路径长度)。
       相似度 = 100 / (1 + 距离)。分数仅用于此配置下的排序，不是概率。

数据约定：
    * 价格形状使用收盘价；开盘价、最高价、最低价不参与这三个特征。
    * 换手率在同一数据源中须采用一致单位；0 合法，负值/空值/无穷值非法。
    * 自动额外读取开始日期之前的历史，用于滚动中位数和一阶差分；滚动
      基准不包含当天。标准化只使用比较区间。
    * 以目标股票区间内的交易日期为基准。其他股票必须覆盖全部这些日期，
      且在这些日期上的特征有效；不填充停牌缺口。历史不足的股票会跳过。
    * 当前库内行情区间约 1 年（20251229 起），起始日期过于靠前时会因
      换手率滚动基准不足而算不出特征，脚本会给出提示。

可直接导入 find_similar_stocks()，返回排名 DataFrame 与跳过原因。
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import date, datetime, timedelta
import math
import os
import re
import sys
from typing import Optional, Sequence, Tuple

import numpy as np
import pandas as pd

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.append(BASE_DIR)

from module_mysql_connection import get_mysql_connection, close_connection

RANK_COLUMNS = ['rank', 'stock_code', 'stock_name', 'distance', 'similarity',
                'total_cost', 'path_length', 'reference_points']
SKIP_COLUMNS = ['stock_code', 'stock_name', 'reason']

# 交易所后缀推断顺序（6 位纯数字代码）
SUFFIX_PRIORITY = ('.SZ', '.SH', '.BJ')

# 相似度阈值（0~1）：score = 1/(1+距离)，等价于 similarity = 100/(1+距离)。
# 低于该阈值的股票会被过滤，不进入返回结果（计入 skipped 并注明原因）。
SIMILARITY_THRESHOLD = 0.65

# 策略显示名（app.py 通过 AST 读取该常量，作为「以股选股」页面的策略名称）
STRATEGY_NAME = '三维DTW量价相似选股'


@dataclass(frozen=True)
class DTWConfig:
    weights: Tuple[float, float, float] = (0.60, 0.25, 0.15)
    window: int = 5
    lookback: int = 20
    min_points: int = 5
    epsilon: float = 1e-8

    def __post_init__(self):
        w = np.asarray(self.weights, dtype=float)
        if w.shape != (3,) or not np.isfinite(w).all() or (w < 0).any():
            raise ValueError('weights 必须为三个非负有限数。')
        if not np.isclose(w.sum(), 1.0, rtol=0, atol=1e-8):
            raise ValueError('三个特征的权重之和必须等于 1。')
        for name, minimum in [('window', 0), ('lookback', 2), ('min_points', 2)]:
            value = getattr(self, name)
            if not isinstance(value, (int, np.integer)) or value < minimum:
                raise ValueError(f'{name} 必须为不小于 {minimum} 的整数。')
        if not math.isfinite(self.epsilon) or self.epsilon <= 0:
            raise ValueError('epsilon 必须是有限正数。')


@dataclass
class SimilarityResult:
    rankings: pd.DataFrame
    skipped: pd.DataFrame
    reference_dates: pd.DatetimeIndex
    target_code: str = ''
    target_name: str = ''


def normalize_date(value: str) -> date:
    """接受 YYYY-MM-DD 或 YYYYMMDD，统一返回 date。"""
    text = str(value).strip()
    for fmt in ('%Y-%m-%d', '%Y%m%d'):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise ValueError(f'日期格式应为 YYYY-MM-DD 或 YYYYMMDD：{value!r}')


# ---------------------------------------------------------------- 股票解析

def resolve_stock(cursor, keyword: str) -> Tuple[str, str]:
    """把「股票名称或代码」解析成 (ts_code, stock_name)。

    依次尝试：ts_code 精确匹配 → 6 位纯数字补交易所后缀 → 股票名称匹配。
    解析不到或有多个同名候选时抛 ValueError。
    """
    key = str(keyword or '').strip()
    if not key:
        raise ValueError('股票名称或代码不能为空。')

    # 1) ts_code 精确匹配（如 000001.SZ）
    cursor.execute("SELECT ts_code, stock_name FROM stock_info_t WHERE ts_code = %s", (key.upper(),))
    row = cursor.fetchone()
    if row:
        return row['ts_code'], row['stock_name'] or ''

    # 2) 6 位纯数字：补 .SZ/.SH/.BJ 后逐个尝试
    if re.fullmatch(r'\d{6}', key):
        candidates = [key + suffix for suffix in SUFFIX_PRIORITY]
        placeholders = ','.join(['%s'] * len(candidates))
        cursor.execute(
            f"SELECT ts_code, stock_name FROM stock_info_t WHERE ts_code IN ({placeholders})",
            candidates)
        found = cursor.fetchall() or []
        if len(found) == 1:
            return found[0]['ts_code'], found[0]['stock_name'] or ''
        if len(found) > 1:
            raise ValueError(f'代码 {key} 对应多只股票：'
                             f'{[(r["ts_code"], r["stock_name"]) for r in found]}，请带上交易所后缀。')
        # stock_info_t 缺失时，退到行情表确认代码存在
        cursor.execute(
            f"SELECT DISTINCT ts_code FROM stock_daily_t WHERE ts_code IN ({placeholders}) LIMIT 1",
            candidates)
        row = cursor.fetchone()
        if row:
            return row['ts_code'], ''

    # 3) 股票名称精确匹配
    cursor.execute("SELECT ts_code, stock_name FROM stock_info_t WHERE stock_name = %s", (key,))
    found = cursor.fetchall() or []
    if len(found) == 1:
        return found[0]['ts_code'], found[0]['stock_name'] or ''
    if len(found) > 1:
        raise ValueError(f'名称 {key} 对应多只股票：'
                         f'{[(r["ts_code"], r["stock_name"]) for r in found]}，请改用股票代码。')

    # 4) 名称模糊匹配，给出候选提示（不做自动选择，避免选错标的）
    cursor.execute(
        "SELECT ts_code, stock_name FROM stock_info_t WHERE stock_name LIKE %s LIMIT 10",
        ('%' + key + '%',))
    similar = cursor.fetchall() or []
    if similar:
        raise ValueError(f'未精确匹配到「{key}」，相近候选：'
                         f'{[(r["ts_code"], r["stock_name"]) for r in similar]}')
    raise ValueError(f'未找到股票：{key!r}。请确认名称或代码是否正确。')


# ---------------------------------------------------------------- 数据加载

def load_price_turnover(cursor, start: date, end: date, history_days: int) -> pd.DataFrame:
    """读取 [start - history_days, end] 的收盘价与换手率。

    换手率优先取 turnover_rate_f（自由流通换手率），为空时回退 turnover_rate。
    返回列：date(int YYYYMMDD) / stock_code / close / turnover。
    """
    if history_days < 0:
        raise ValueError('history_days 不能为负数。')
    lower = (start - timedelta(days=history_days)).strftime('%Y%m%d')
    upper = (end + timedelta(days=1)).strftime('%Y%m%d')
    cursor.execute("""
        SELECT d.ts_code AS stock_code,
               d.trade_date AS date,
               d.close AS close,
               COALESCE(b.turnover_rate_f, b.turnover_rate) AS turnover
        FROM stock_daily_t d
        LEFT JOIN stock_daily_basic_info_t b
               ON d.ts_code = b.ts_code AND d.trade_date = b.trade_date
        WHERE d.trade_date >= %s AND d.trade_date < %s
          AND d.close > 0
    """, (lower, upper))
    rows = cursor.fetchall() or []
    if not rows:
        raise ValueError(f'行情表在 {lower} ~ {upper} 区间内没有数据。')
    df = pd.DataFrame([dict(r) for r in rows])
    # 日期保持 8 位整数，交给 _clean 走紧凑格式解析
    df['date'] = df['date'].astype(str).astype('int64')
    for col in ('close', 'turnover'):
        df[col] = pd.to_numeric(df[col], errors='coerce')
    return df


# ---------------------------------------------------------------- 核心算法

def _clean(data: pd.DataFrame) -> pd.DataFrame:
    required = ['date', 'stock_code', 'close', 'turnover']
    missing = set(required) - set(data.columns)
    if missing:
        raise ValueError(f'输入数据缺少列：{sorted(missing)}')
    df = data[required].copy()
    if df.empty:
        raise ValueError('查询区间内没有数据。')
    if df['stock_code'].isna().any():
        raise ValueError('股票代码不能为 NULL。')
    df['stock_code'] = df['stock_code'].astype(str).str.strip()
    if df['stock_code'].eq('').any():
        raise ValueError('股票代码不能为空。')
    # Do not interpret integer YYYYMMDD as Unix nanoseconds.
    raw_dates = df['date']
    if pd.api.types.is_numeric_dtype(raw_dates):
        df['date'] = pd.to_datetime(raw_dates.astype(str), format='%Y%m%d', errors='coerce')
    else:
        as_text = raw_dates.astype(str).str.strip()
        if as_text.str.fullmatch(r'\d{8}').all():
            df['date'] = pd.to_datetime(as_text, format='%Y%m%d', errors='coerce')
        else:
            df['date'] = pd.to_datetime(raw_dates, errors='coerce')
    if df['date'].isna().any():
        raise ValueError('存在无法解析的日期。')
    df['date'] = df['date'].dt.normalize()
    if df.duplicated(['stock_code', 'date']).any():
        raise ValueError('存在同一股票同一天的重复记录；请先消除重复数据。')
    for col in ['close', 'turnover']:
        df[col] = pd.to_numeric(df[col], errors='coerce').replace([np.inf, -np.inf], np.nan)
    df.loc[df['close'] <= 0, 'close'] = np.nan
    df.loc[df['turnover'] < 0, 'turnover'] = np.nan
    return df.sort_values(['stock_code', 'date']).reset_index(drop=True)


def _features(group: pd.DataFrame, dates: pd.DatetimeIndex, config: DTWConfig) -> np.ndarray:
    g = group.set_index('date').sort_index()
    if not dates.isin(g.index).all():
        raise ValueError('缺少目标股票的部分交易日记录')
    current = g.loc[dates]
    if current[['close', 'turnover']].isna().any().any():
        raise ValueError('比较区间存在非法或缺失的收盘价/换手率')
    turnover = g['turnover']
    base = turnover.shift(1).rolling(config.lookback, min_periods=config.lookback).median()
    relative = turnover / (base + config.epsilon)
    log_turnover = np.log(turnover + config.epsilon)
    raw = pd.DataFrame({
        'price': np.log(g['close']),
        'relative_turnover': np.log(relative + config.epsilon),
        'turnover_speed': log_turnover.diff(),
    }, index=g.index).loc[dates].to_numpy(dtype=np.float64)
    if not np.isfinite(raw).all():
        # raw 的行顺序与 dates 一致，据此定位缺失区间
        bad_rows = np.flatnonzero(~np.isfinite(raw).all(axis=1))
        first = dates[bad_rows[0]].strftime('%Y-%m-%d')
        last = dates[bad_rows[-1]].strftime('%Y-%m-%d')
        raise ValueError(
            f'收盘价/换手率缺失或历史不足（{first} ~ {last}，窗口内 {len(bad_rows)} 个交易日受影响）；'
            f'滚动中位数需要前 {config.lookback} 个观测。'
            '请先补齐 stock_daily_basic_info_t 对应交易日数据，或增大 --history-days')
    std = raw.std(axis=0, ddof=0)
    constant = std <= config.epsilon
    values = (raw - raw.mean(axis=0)) / np.where(constant, 1.0, std)
    values[:, constant] = 0.0
    return np.ascontiguousarray(values)


def dtw_distance(x: np.ndarray, y: np.ndarray,
                 weights: Sequence[float] = (0.60, 0.25, 0.15),
                 window: int = 5) -> Tuple[float, float, int]:
    """返回 (路径归一化距离, 最小累计成本, 路径长度)。

    使用两行 DP 数组，空间 O(len(y))；共用一个三维对齐路径。
    成本相同的前驱优先选择较短路径；仍相同时优先对角线。
    """
    x, y = np.asarray(x, dtype=np.float64), np.asarray(y, dtype=np.float64)
    config = DTWConfig(weights=tuple(weights), window=window)
    if x.ndim != 2 or y.ndim != 2 or x.shape[1] != 3 or y.shape[1] != 3:
        raise ValueError('DTW 输入必须为形状 (交易日数, 3) 的数组。')
    if not len(x) or not len(y) or not np.isfinite(x).all() or not np.isfinite(y).all():
        raise ValueError('DTW 输入不能为空，且只能包含有限数。')
    n, m = len(x), len(y)
    if abs(n - m) > window:
        raise ValueError('序列长度差超过 window，不存在合法对齐路径。')
    w = np.asarray(config.weights, dtype=float)
    previous = np.full(m + 1, np.inf)
    previous_len = np.zeros(m + 1, dtype=np.int64)
    current = np.full(m + 1, np.inf)
    current_len = np.zeros(m + 1, dtype=np.int64)
    previous[0] = 0.0
    for i in range(1, n + 1):
        lo, hi = max(1, i - window), min(m, i + window)
        # Reset only the active band and its left sentinel, rather than O(m)
        # entries every row. The upper band boundary advances monotonically.
        current[lo - 1:hi + 1] = np.inf
        current_len[lo - 1:hi + 1] = 0
        delta = y[lo - 1:hi] - x[i - 1]
        local = np.sum(delta * delta * w, axis=1)
        for offset, j in enumerate(range(lo, hi + 1)):
            options = ((previous[j - 1], previous_len[j - 1], 0),
                       (previous[j], previous_len[j], 1),
                       (current[j - 1], current_len[j - 1], 2))
            cost, length, _ = min(options)
            if np.isfinite(cost):
                current[j] = cost + local[offset]
                current_len[j] = length + 1
        previous, current = current, previous
        previous_len, current_len = current_len, previous_len
    total, length = float(previous[m]), int(previous_len[m])
    if not math.isfinite(total) or length == 0:
        raise ValueError('不存在有限成本的合法对齐路径。')
    return math.sqrt(max(total / length, 0.0)), total, length


def calculate_similarities(data: pd.DataFrame, stock_code: str, start_date: str,
                           end_date: str, config: Optional[DTWConfig] = None,
                           name_map: Optional[dict] = None,
                           min_similarity: float = 0.0) -> SimilarityResult:
    """对参考股票与区间内其他股票逐一比较；返回完整排名及跳过原因。

    min_similarity（0~1）为相似度下限：score = 1/(1+距离)，低于该值的股票
    不计入排名，改为写入 skipped 并注明原因（默认 0 表示不过滤）。
    """
    config = config or DTWConfig()
    if not 0 <= min_similarity <= 1:
        raise ValueError('相似度阈值必须在 0 ~ 1 之间。')
    start = pd.Timestamp(normalize_date(start_date))
    end = pd.Timestamp(normalize_date(end_date))
    if start > end:
        raise ValueError('开始日期不能晚于结束日期。')
    code = str(stock_code).strip()
    df = _clean(data)
    # Ignore observations after end_date, even if the caller supplies extra data.
    df = df[df['date'] <= end]
    target = df[df['stock_code'] == code]
    if target.empty:
        raise ValueError(f'目标股票不存在：{code!r}。请检查前导零或交易所后缀。')
    dates = pd.DatetimeIndex(target.loc[target['date'].between(start, end), 'date'])
    if len(dates) < config.min_points:
        raise ValueError(f'目标股票区间只有 {len(dates)} 条记录，至少需要 {config.min_points} 条。')
    try:
        reference = _features(target, dates, config)
    except ValueError as exc:
        raise ValueError(f'目标股票无法计算特征：{exc}。可增大 --history-days，'
                         '或在有依据时减小 --lookback。') from exc
    name_map = name_map or {}
    active = set(df.loc[df['date'].between(start, end), 'stock_code'])
    rows, skipped = [], []
    for other, group in df.groupby('stock_code', sort=True):
        if other == code or other not in active:
            continue
        try:
            features = _features(group, dates, config)
            distance, cost, length = dtw_distance(reference, features, config.weights, config.window)
        except ValueError as exc:
            skipped.append({'stock_code': other,
                            'stock_name': name_map.get(other, ''),
                            'reason': str(exc)})
            continue
        similarity = 100.0 / (1.0 + distance)
        # 阈值过滤：score 用 0~1 口径，与 similarity/100 等价
        if min_similarity > 0 and similarity / 100.0 < min_similarity:
            skipped.append({'stock_code': other,
                            'stock_name': name_map.get(other, ''),
                            'reason': f'相似度 {similarity / 100.0:.4f} 低于阈值 {min_similarity:.2f}'})
            continue
        rows.append({'stock_code': other,
                     'stock_name': name_map.get(other, ''),
                     'distance': distance,
                     'similarity': similarity, 'total_cost': cost,
                     'path_length': length, 'reference_points': len(dates)})
    rankings = pd.DataFrame(rows, columns=RANK_COLUMNS[1:])
    rankings = rankings.sort_values(['distance', 'stock_code'], kind='stable').reset_index(drop=True)
    rankings.insert(0, 'rank', np.arange(1, len(rankings) + 1))
    return SimilarityResult(rankings, pd.DataFrame(skipped, columns=SKIP_COLUMNS), dates,
                            target_code=code, target_name=name_map.get(code, ''))


# ---------------------------------------------------------------- 对外接口

def find_similar_stocks(stock: str, start_date: str, end_date: str,
                        config: Optional[DTWConfig] = None,
                        history_days: Optional[int] = None,
                        min_similarity: Optional[float] = None,
                        conn=None) -> SimilarityResult:
    """查询本地数据表，返回与「股票名称或代码」在区间内量价形态最相似的其他股票。

    参数：
      stock:        股票名称（如「平安银行」）或代码（000001 / 000001.SZ）
      start_date:   起始日期，YYYY-MM-DD 或 YYYYMMDD（含当天）
      end_date:     结束日期，同上
      config:       DTWConfig，缺省权重 (0.60, 0.25, 0.15)、window=5、lookback=20
      history_days: 额外读取的历史自然日数，缺省 max(90, lookback*4)
      min_similarity: 相似度阈值（0~1），低于该值的股票被过滤，缺省 SIMILARITY_THRESHOLD
      conn:         可传入已有 MySQL 连接；为空时自动建立并关闭
    返回 SimilarityResult（rankings 已按距离升序、含 stock_name 与 similarity 得分）。
    """
    config = config or DTWConfig()
    if min_similarity is None:
        min_similarity = SIMILARITY_THRESHOLD
    if not 0 <= min_similarity <= 1:
        raise ValueError('相似度阈值必须在 0 ~ 1 之间。')
    start, end = normalize_date(start_date), normalize_date(end_date)
    if start > end:
        raise ValueError('开始日期不能晚于结束日期。')
    history = history_days if history_days is not None else max(90, config.lookback * 4)

    own_conn = conn is None
    if own_conn:
        conn = get_mysql_connection()
        if not conn:
            raise ValueError('数据库连接失败，请检查 module_mysql_connection 配置。')
    try:
        with conn.cursor() as cursor:
            ts_code, name = resolve_stock(cursor, stock)
            data = load_price_turnover(cursor, start, end, history)
            # 名称映射只取结果里出现的代码，避免全表载入
            codes = set(data['stock_code'].unique())
            name_map = {}
            code_list = sorted(codes)
            for i in range(0, len(code_list), 500):
                chunk = code_list[i:i + 500]
                placeholders = ','.join(['%s'] * len(chunk))
                cursor.execute(
                    f"SELECT ts_code, stock_name FROM stock_info_t WHERE ts_code IN ({placeholders})",
                    chunk)
                for r in (cursor.fetchall() or []):
                    name_map[r['ts_code']] = r['stock_name'] or ''
            name_map.setdefault(ts_code, name)
    finally:
        if own_conn and conn:
            close_connection(conn)

    result = calculate_similarities(data, ts_code, start_date, end_date, config, name_map,
                                    min_similarity)
    result.target_name = name or result.target_name
    return result


# ---------------------------------------------------------------- CLI

def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('stock', help='目标股票名称或代码（000001 / 000001.SZ / 平安银行）')
    parser.add_argument('start_date', help='开始日期，YYYY-MM-DD 或 YYYYMMDD（含当天）')
    parser.add_argument('end_date', help='结束日期，YYYY-MM-DD 或 YYYYMMDD（含当天）')
    parser.add_argument('--weights', type=float, nargs=3, default=(0.60, 0.25, 0.15),
                        metavar=('PRICE', 'RELATIVE_TURNOVER', 'TURNOVER_SPEED'))
    parser.add_argument('--window', type=int, default=5, help='最大对齐错位交易日数，默认 5')
    parser.add_argument('--lookback', type=int, default=20, help='换手率历史中位数窗口，默认 20 条观测')
    parser.add_argument('--min-points', type=int, default=5, help='参考区间最少记录数，默认 5')
    parser.add_argument('--epsilon', type=float, default=1e-8)
    parser.add_argument('--history-days', type=int, default=None,
                        help='额外读取的历史自然日数，默认 max(90, lookback*4)')
    parser.add_argument('--top', type=int, default=20, help='终端显示前 N 条，默认 20')
    parser.add_argument('--min-similarity', type=float, default=SIMILARITY_THRESHOLD,
                        help='相似度阈值 0~1（score = 1/(1+距离)，等价于 similarity/100），'
                             '低于该值的股票被过滤；默认 %.2f，传 0 关闭过滤' % SIMILARITY_THRESHOLD)
    parser.add_argument('--output', type=str, default=None,
                        help='可选 CSV 路径；不给则只打印不落盘')
    return parser


def save_selected_stocks(result: 'SimilarityResult', top: int, end_date: str) -> None:
    """把相似度排名结果写入选股结果表，供页面「相似选股」历史结果展示与后续回测。

    写入 strategy_selected_stock_daily_t（主键 ts_code + selected_date，策略名追加），
    入库失败只告警，不影响命令行输出结果。
    """
    if result.rankings.empty:
        return
    rows = [{'ts_code': row.stock_code,
             'stock_name': row.stock_name,
             'selected': 1,
             # 表内 similarity 统一 0~1 口径（与余弦策略一致）；脚本内部为 0~100
             'similarity': round(row.similarity / 100.0, 6),
             'template_stock_name': result.target_name}
            for row in result.rankings.head(top).itertuples(index=False)]
    selected_date = str(end_date).replace('-', '')
    try:
        from module_insert_strategy_selected_record import record_selected_stocks
        record_selected_stocks(STRATEGY_NAME, rows, selected_date)
        print(f'💾 选股结果已写入 strategy_selected_stock_daily_t'
              f'（{selected_date}，{len(rows)} 只）')
    except Exception as exc:
        print(f'⚠️ 选股结果入库失败（不影响查询结果）：{exc}', file=sys.stderr)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = make_parser()
    args = parser.parse_args(argv)
    try:
        config = DTWConfig(tuple(args.weights), args.window, args.lookback,
                           args.min_points, args.epsilon)
        if args.top < 1:
            raise ValueError('--top 至少为 1。')
        result = find_similar_stocks(args.stock, args.start_date, args.end_date,
                                     config, args.history_days, args.min_similarity)
        # 以下输出格式与「以股选股」页面日志解析约定一致：
        #   含「目标股票」的行 → 解析模板代码；含「日期区间」的行 → 解析结果日期；
        #   「相似度排名」之后的 "序号. 代码 ... 相似度=x" 行 → 解析股票列表
        print(f'🔍 {STRATEGY_NAME} — 目标股票 {result.target_code} '
              f'{result.target_name} {args.start_date}~{args.end_date}')
        print(f'📅 日期区间: {args.start_date} ~ {args.end_date}'
              f'（{len(result.reference_dates)} 个交易日）')
        print(f'⚙️ 特征权重={config.weights} 对齐窗口={config.window} '
              f'换手率窗口={config.lookback} 相似度阈值={args.min_similarity:.2f}')
        print(f'📊 有效候选 {len(result.rankings)} 只，跳过/过滤 {len(result.skipped)} 只')

        if result.rankings.empty:
            print('没有相似度达到阈值的候选股票。')
            if not result.skipped.empty:
                print('跳过示例：')
                print(result.skipped.head(args.top).to_string(index=False))
        else:
            view = result.rankings.head(args.top)
            print(f'\n🔥 相似度排名前{len(view) + 1}：')
            # 第一行固定为模板股票自身（相似度 1.0000），与其他以股选股脚本保持一致
            print(f'  1. {result.target_code:<11} {result.target_name} 相似度=1.0000')
            for i, row in enumerate(view.itertuples(index=False), 2):
                print(f'{i:>3}. {row.stock_code:<11} {row.stock_name} '
                      f'相似度={row.similarity / 100.0:.4f} 距离={row.distance:.6f}')
        if args.output:
            if not args.output.lower().endswith('.csv'):
                raise ValueError('--output 必须以 .csv 结尾。')
            result.rankings.to_csv(args.output, index=False, encoding='utf-8-sig',
                                   float_format='%.10g')
            print(f'完整排名已写入：{os.path.abspath(args.output)}')
        # 持久化：结果写入 strategy_selected_stock_daily_t，切换页面后仍可查看
        save_selected_stocks(result, args.top, args.end_date)
        return 0
    except (ValueError, FileNotFoundError) as exc:
        print(f'错误：{exc}', file=sys.stderr)
        return 2
    except Exception as exc:
        print(f'执行失败（{type(exc).__name__}）：{exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())

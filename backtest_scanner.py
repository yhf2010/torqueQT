#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
策略回测扫描器 (backtest_scanner.py)

不依赖 strategy_selected_stock_daily_t 表，直接从历史行情扫描生成选股记录。
对日期范围内每个交易日 D，截取 trade_date <= D 的数据切片传给策略 analyze 函数，
模拟"当日执行"的行为，收集符合条件的 (ts_code, trade_date, stock_name, strategy) 记录。

数据源（按优先级）：
  1. stock_history_data/stock_data_train_{yyyyMM}.csv  2016 年至今全市场日线（主力数据源）
  2. stock_history_data/basic_data_train_{yyyyMM}.csv  同期市值/换手率（可选，
     缺失时 total_mv / circ_mv 为 None，按市值过滤的策略将选不出股票）
  3. stock_daily_t 覆盖同名交易日的行情（数据库优先，保证近期数据与实盘口径一致）
  4. stock_history_data/index_data_train_{yyyyMM}.csv  交易日历（上证指数）

派生字段：pre_close / pct_chg / ma5 / ma30 由收盘价序列在本地计算，
CSV 无复权因子，qfq_adj_factor 统一填 1.0（即不复权口径）。

用法：
  from backtest_scanner import scan_strategy
  records = scan_strategy('120日新高选股策略', '20160101', '20261231')
  # → [{'ts_code': '000001.SZ', 'stock_name': '平安银行', 'trade_date': '20260205', ...}, ...]
"""

import importlib
import inspect
import math
import os
import sys
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.append(BASE_DIR)

from module_mysql_connection import get_mysql_connection, close_connection
from module_stock_price_source import load_index_series


# ===============================================================
# 策略注册表：策略中文名 → {模块名, analyze 函数名, 所需最小回看天数, 策略标签}
# 每个策略 analyze 函数输入 list[dict]（DB 行记录），输出 list[dict]（含 ts_code, stock_name）
# ===============================================================
STRATEGY_REGISTRY = {
    '120日新高选股策略': {
        'module': 'select_newhigh_in_120d',
        'analyze': 'analyze_newhigh_stocks',
        'min_lookback': 170,
        'type': 'df',   # 输入 DataFrame
        'label': '120日新高选股策略',
    },
    '放量涨停回调选股': {
        'module': 'select_limitup_1d',
        'analyze': 'analyze_stocks',
        'min_lookback': 5,
        'type': 'list',  # 输入 list[dict]
        'label': '放量涨停回调选股',
    },
    '底部反弹选股': {
        'module': 'select_bottom_bounce',
        'analyze': 'analyze_stocks',
        'min_lookback': 210,   # 策略按近 200 个交易日（MIN_BARS=200）做区间/最低点判定
        'type': 'list',
        'label': '底部反弹选股',
    },
    '2浪日线选股': {
        'module': 'select_2wave_daily',
        'analyze': 'analyze_stocks',
        'min_lookback': 170,
        'type': 'list',
        'label': '2浪日线选股',
    },
    'V形反转选股': {
        'module': 'select_v_reverse',
        'analyze': 'analyze_stocks',
        'min_lookback': 250,
        'type': 'list',
        'label': 'V形反转选股',
    },
    'MA30MA5缠绕选股': {
        'module': 'select_ma30_ma5_entwine',
        'analyze': 'analyze_for_backtest',
        # 切片内 MA5/MA30 需自算：30 根预热 + 30 个有效偏离值（C4），C3 再要 10 根
        'min_lookback': 60,
        'type': 'list',
        'label': 'MA30MA5缠绕选股',
    },
    '30日均线斜率选股': {
        'module': 'select_ma30_xielv',
        'analyze': 'analyze_for_backtest',
        'min_lookback': 70,   # MIN_BARS = MA_PERIOD(30) + SLOPE_WINDOW(40)
        'type': 'df',
        'label': '30日均线斜率选股',
    },
    '波浪理论2浪末/3浪初': {
        'module': 'select_wave23_scanner',
        'analyze': 'analyze_for_backtest',
        'min_lookback': 120,   # MAX_KLINES（识别下限 MIN_KLINES=60 根）
        'type': 'df',
        'label': '波浪理论2浪末/3浪初',
    },
}


# ===============================================================
# 历史行情数据源：stock_history_data 月度 CSV + stock_daily_t 覆盖
# ===============================================================
TRAIN_DIR = os.path.join(BASE_DIR, 'stock_history_data')
PRICE_PREFIX = 'stock_data_train_'
BASIC_PREFIX = 'basic_data_train_'
CALENDAR_INDEX = '000001.SH'   # 交易日历取上证指数 CSV

# 统一行情列（与 stock_daily_t 对齐，CSV 缺失的列以默认值填充）
DATA_COLUMNS = ['ts_code', 'trade_date', 'open', 'high', 'low', 'close',
                'pre_close', 'vol', 'amount', 'pct_chg',
                'ma5', 'ma30', 'qfq_adj_factor', 'turning_point',
                'short_strength_score', 'total_mv', 'circ_mv',
                'turnover_rate_f', 'stock_name']

# CSV 原始列 → 统一列
PRICE_RENAME = {'股票代码': 'ts_code', '日期': 'trade_date', '开盘价': 'open',
                '收盘价': 'close', '最高价': 'high', '最低价': 'low',
                '成交量': 'vol', '成交额': 'amount'}
BASIC_RENAME = {'股票代码': 'ts_code', '日期': 'trade_date',
                '总市值': 'total_mv', '流通市值': 'circ_mv',
                '换手率_自由流通': 'turnover_rate_f'}

# CSV 不含的字段默认值（策略用 .get() 读取，NaN 在输出前统一转 None）
DATA_DEFAULTS = {'pre_close': np.nan, 'pct_chg': np.nan, 'ma5': np.nan, 'ma30': np.nan,
                 'qfq_adj_factor': 1.0, 'turning_point': np.nan,
                 'short_strength_score': np.nan, 'total_mv': np.nan,
                 'circ_mv': np.nan, 'turnover_rate_f': np.nan, 'stock_name': ''}

# 数值列（输出给策略前把 NaN 转 None，避免策略里 float(nan) 造成脏数据）
NAN_TO_NONE_COLUMNS = ('pre_close', 'pct_chg', 'turning_point', 'short_strength_score',
                       'total_mv', 'circ_mv', 'turnover_rate_f')

NUMERIC_COLUMNS = ('open', 'high', 'low', 'close', 'pre_close', 'vol', 'amount',
                   'pct_chg', 'ma5', 'ma30', 'qfq_adj_factor', 'turning_point',
                   'short_strength_score', 'total_mv', 'circ_mv', 'turnover_rate_f')

# 最小回看交易日：即使策略注册表声明更短，也要保证 MA30（30 日）等指标可算
MIN_LOOKBACK_DAYS = 60


def _month_keys(start_date, end_date):
    """[start_date, end_date] 覆盖的自然月列表（'yyyyMM'，升序）。"""
    y, m = start_date // 10000, start_date // 100 % 100
    ey, em = end_date // 10000, end_date // 100 % 100
    keys = []
    while (y, m) <= (ey, em):
        keys.append('%04d%02d' % (y, m))
        m += 1
        if m > 12:
            m, y = 1, y + 1
    return keys


class TrainMarketData:
    """stock_history_data 月度 CSV 的懒加载缓存（按月读、按月缓存）。

    只加载扫描涉及的月份，避免把 2016 年至今全历史一次性读进内存；
    单月个股行情约 10 万行、市值约 10 万行。
    """

    def __init__(self, data_dir=TRAIN_DIR):
        self.data_dir = data_dir
        self.available = os.path.isdir(data_dir)
        self._price = {}
        self._basic = {}

    def _price_month(self, ym):
        if ym in self._price:
            return self._price[ym]
        df = pd.DataFrame()
        path = os.path.join(self.data_dir, PRICE_PREFIX + ym + '.csv')
        if os.path.isfile(path):
            raw = pd.read_csv(path, encoding='utf-8-sig',
                              usecols=list(PRICE_RENAME.keys()),
                              dtype={'股票代码': str, '日期': 'int64'})
            df = raw.rename(columns=PRICE_RENAME)
            for col in ('open', 'close', 'high', 'low', 'vol', 'amount'):
                df[col] = pd.to_numeric(df[col], errors='coerce')
            df = df[df['close'] > 0]
        self._price[ym] = df
        return df

    def _basic_month(self, ym):
        if ym in self._basic:
            return self._basic[ym]
        df = pd.DataFrame()
        path = os.path.join(self.data_dir, BASIC_PREFIX + ym + '.csv')
        if os.path.isfile(path):
            raw = pd.read_csv(path, encoding='utf-8-sig',
                              usecols=list(BASIC_RENAME.keys()),
                              dtype={'股票代码': str, '日期': 'int64'})
            df = raw.rename(columns=BASIC_RENAME)
            for col in ('total_mv', 'circ_mv', 'turnover_rate_f'):
                df[col] = pd.to_numeric(df[col], errors='coerce')
        self._basic[ym] = df
        return df

    def load(self, start_date, end_date):
        """读取 [start_date, end_date] 全市场行情 + 市值（未做派生计算）。"""
        start_date, end_date = int(start_date), int(end_date)
        keys = _month_keys(start_date, end_date)

        frames = [self._price_month(ym) for ym in keys]
        frames = [f for f in frames if not f.empty]
        if not frames:
            return pd.DataFrame(columns=DATA_COLUMNS)
        df = pd.concat(frames, ignore_index=True)
        df = df[(df['trade_date'] >= start_date) & (df['trade_date'] <= end_date)]

        basic_frames = [self._basic_month(ym) for ym in keys]
        basic_frames = [f for f in basic_frames if not f.empty]
        if basic_frames:
            bdf = pd.concat(basic_frames, ignore_index=True)
            bdf = bdf[(bdf['trade_date'] >= start_date) & (bdf['trade_date'] <= end_date)]
            df = df.merge(bdf, on=['ts_code', 'trade_date'], how='left')
        return df


def _load_db_window(cursor, start_date, end_date):
    """stock_daily_t + 市值表，供覆盖 CSV（同一交易日以数据库为准）。"""
    cursor.execute("""
        SELECT d.ts_code, d.trade_date, d.open, d.high, d.low, d.close, d.pre_close,
               d.vol, d.amount, d.pct_chg, d.ma5, d.ma30, d.qfq_adj_factor,
               d.turning_point, d.short_strength_score,
               b.total_mv, b.circ_mv, b.turnover_rate_f
        FROM stock_daily_t d
        LEFT JOIN stock_daily_basic_info_t b
               ON d.ts_code = b.ts_code AND d.trade_date = b.trade_date
        WHERE d.trade_date >= %s AND d.trade_date <= %s
    """, (start_date, end_date))
    rows = cursor.fetchall() or []
    if not rows:
        return pd.DataFrame(columns=DATA_COLUMNS)
    df = pd.DataFrame([dict(r) for r in rows])
    for col in NUMERIC_COLUMNS:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors='coerce')
    return df


def _stock_name_map(cursor):
    """当前股票名称映射（退市股可能查不到，对应空串）。"""
    cursor.execute("SELECT ts_code, stock_name FROM stock_info_t")
    return {r['ts_code']: (r['stock_name'] or '') for r in (cursor.fetchall() or [])}


def _enrich(df):
    """补齐派生列：pre_close / pct_chg / ma5 / ma30，并把 NaN 转成 None。"""
    if df.empty:
        return df
    for col, default in DATA_DEFAULTS.items():
        if col not in df.columns:
            df[col] = default

    df = df.sort_values(['ts_code', 'trade_date'], kind='mergesort')
    grouped = df.groupby('ts_code', sort=False)['close']
    # 数据库已带 pre_close 的行保留原值，其余由上一交易日收盘价推出
    df['pre_close'] = df['pre_close'].where(df['pre_close'].notna(), grouped.shift(1))
    df['pct_chg'] = (df['close'] / df['pre_close'] - 1) * 100

    for col, win in (('ma5', 5), ('ma30', 30)):
        calc = df.groupby('ts_code', sort=False)['close'].transform(
            lambda s, w=win: s.rolling(w).mean())
        df[col] = df[col].where(df[col].notna(), calc)

    if 'stock_name' in df.columns:
        df['stock_name'] = df['stock_name'].fillna('')
    else:
        df['stock_name'] = ''

    for col in NAN_TO_NONE_COLUMNS:
        df[col] = df[col].astype(object).where(df[col].notna(), None)
    return df.reset_index(drop=True)


def _load_window(feed, cursor, start_date, end_date, name_map):
    """加载一个扫描窗口的行情：CSV（2016 至今）为主，stock_daily_t 覆盖。

    返回完成派生计算的 DataFrame，列见 DATA_COLUMNS。
    """
    parts = []
    if feed.available:
        csv_df = feed.load(start_date, end_date)
        if not csv_df.empty:
            parts.append(csv_df)
    if cursor is not None:
        db_df = _load_db_window(cursor, start_date, end_date)
        if not db_df.empty:
            parts.append(db_df)
    if not parts:
        return pd.DataFrame(columns=DATA_COLUMNS)

    merged = pd.concat(parts, ignore_index=True, sort=False)
    # CSV 的日期是整数、数据库是字符串，先统一为整数，后面才能正确去重与比较
    merged['trade_date'] = pd.to_numeric(merged['trade_date'], errors='coerce').astype('int64')
    # 数据库优先：同一 (ts_code, trade_date) 保留后加入的数据库记录
    merged = merged.drop_duplicates(subset=['ts_code', 'trade_date'], keep='last')

    if 'stock_name' not in merged.columns:
        merged['stock_name'] = ''
    merged['stock_name'] = merged['stock_name'].fillna('')
    missing = merged['stock_name'] == ''
    if missing.any():
        merged.loc[missing, 'stock_name'] = (
            merged.loc[missing, 'ts_code'].map(name_map).fillna(''))
    return _enrich(merged)


def _group_by_month(trade_dates):
    """交易日按自然月分组，返回 [(yyyyMM, [日期...]), ...]。"""
    buckets = {}
    for d in trade_dates:
        buckets.setdefault(d[:6], []).append(d)
    return sorted(buckets.items())


def get_trade_dates(start_date, end_date):
    """[start_date, end_date] 内的交易日列表（升序）。

    指数 CSV（2016 至今）与 stock_daily_t 取并集，保证 CSV 尾部缺失的
    最新交易日、以及数据库独有的日期都能覆盖到。
    """
    start_date, end_date = int(start_date), int(end_date)
    dates = set()
    try:
        idx_dates, _ = load_index_series(CALENDAR_INDEX, start_date, end_date)
        dates.update(int(x) for x in idx_dates)
    except Exception:
        pass

    conn = get_mysql_connection()
    if conn:
        try:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT DISTINCT trade_date FROM stock_daily_t
                    WHERE trade_date >= %s AND trade_date <= %s
                """, (start_date, end_date))
                dates.update(int(r['trade_date']) for r in (cur.fetchall() or []))
        finally:
            close_connection(conn)
    return [str(x) for x in sorted(dates)]


def _records_to_df(records):
    """list[dict] → pandas DataFrame。"""
    if not records:
        return pd.DataFrame()
    df = pd.DataFrame(records)
    for col in ('open', 'high', 'low', 'close', 'pre_close', 'vol', 'amount',
                'pct_chg', 'ma5', 'ma30', 'qfq_adj_factor',
                'total_mv', 'circ_mv', 'turnover_rate_f'):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors='coerce')
    return df


def _invoke(func, data, target_date):
    """调用策略 analyze：按函数签名决定是否补 target_date（如 select_limitup_1d）。"""
    try:
        names = list(inspect.signature(func).parameters)
    except (TypeError, ValueError):
        return func(data)
    if len(names) >= 2 and names[1] == 'target_date':
        return func(data, target_date)
    return func(data)


def _call_analyze(strategy_name, data_slice, target_date=None):
    """动态调用策略 analyze 函数，兼容 DataFrame 和 list[dict] 两种输入。

    关键：策略 analyze 函数内部常调用 get_target_date() / get_trade_date()
    返回"今天"，扫描模式下需要替换为当前扫描日期 target_date。
    这里通过猴子补丁覆盖模块级函数。

    返回 list[dict]，每个元素至少含 ts_code, stock_name。
    """
    reg = STRATEGY_REGISTRY.get(strategy_name)
    if not reg:
        return []

    try:
        mod = importlib.import_module(reg['module'])
        func = getattr(mod, reg['analyze'])
    except (ImportError, AttributeError) as e:
        print(f"⚠️ 加载策略 {strategy_name} 失败: {e}")
        return []

    # 猴子补丁：覆盖模块中的日期函数，让策略以 target_date 为"今天"
    patched = []
    if target_date:
        for fn_name in ('get_target_date', 'get_trade_date'):
            if hasattr(mod, fn_name):
                original = getattr(mod, fn_name)
                setattr(mod, fn_name, lambda: target_date)
                patched.append((mod, fn_name, original))

    try:
        if reg['type'] == 'df':
            # DataFrame 输入（扫描时切片本身就是 DataFrame，直接复用避免二次转换）
            df = data_slice if isinstance(data_slice, pd.DataFrame) else _records_to_df(data_slice)
            if df.empty:
                return []
            result = _invoke(func, df, target_date)
        else:
            # list[dict] 输入
            records = (data_slice if isinstance(data_slice, list)
                       else data_slice.to_dict('records'))
            result = _invoke(func, records or [], target_date)
    except Exception as e:
        print(f"⚠️ 策略 {strategy_name} analyze 执行异常: {e}")
        return []
    finally:
        # 恢复被猴子补丁覆盖的日期函数
        for mod, fn_name, original in patched:
            setattr(mod, fn_name, original)

    if not result:
        return []

    # 统一输出格式：确保每条含 ts_code, stock_name
    normalized = []
    for r in result:
        if isinstance(r, dict) and r.get('ts_code'):
            normalized.append({
                'ts_code': r['ts_code'],
                'stock_name': r.get('stock_name', ''),
            })
    return normalized


def _slice_for_date(window_df, load_start, day, lookback_days):
    """切出「截至 day 的 lookback 窗口」行情，trade_date 统一转字符串。

    策略内部会做字符串比较（如 records[-1]['trade_date'] == target_date），
    而 CSV/数据库取出的日期为整数，必须在交给策略前转换。
    """
    sub = window_df[(window_df['trade_date'] > load_start)
                    & (window_df['trade_date'] <= int(day))]
    if sub.empty:
        return sub
    sub = sub.groupby('ts_code', sort=False).tail(lookback_days)
    return sub.assign(trade_date=sub['trade_date'].astype(str))


def _scan_month_task(task):
    """扫描一个自然月的选股记录（进程池任务，参数需可 pickle）。

    task = (strategy_name, month_dates, load_start, chunk_end, data_dir, lookback_days)
    每个进程独立打开数据库连接（仅用于覆盖近期行情）与 CSV 缓存。
    """
    (strategy_name, month_dates, load_start, chunk_end,
     data_dir, lookback_days) = task

    feed = TrainMarketData(data_dir)
    conn = get_mysql_connection()
    name_map = {}
    if conn:
        try:
            with conn.cursor() as cur:
                name_map = _stock_name_map(cur)
        except Exception:
            name_map = {}

    records = []
    try:
        if conn:
            with conn.cursor() as cur:
                window_df = _load_window(feed, cur, load_start, chunk_end, name_map)
        else:
            window_df = _load_window(feed, None, load_start, chunk_end, name_map)
        if window_df.empty:
            return records
        for d in month_dates:
            slice_df = _slice_for_date(window_df, load_start, d, lookback_days)
            if slice_df.empty:
                continue
            for q in _call_analyze(strategy_name, slice_df, d):
                records.append({
                    'ts_code': q['ts_code'],
                    'stock_name': q.get('stock_name') or name_map.get(q['ts_code'], ''),
                    'trade_date': d,
                    'strategy': strategy_name,
                })
    finally:
        if conn:
            close_connection(conn)
    return records


def scan_strategy(strategy_name, start_date, end_date, progress_cb=None,
                  data_dir=None, workers=1):
    """扫描指定策略在日期范围内的选股记录。

    参数：
      strategy_name: 策略中文名（需在 STRATEGY_REGISTRY 中注册）
      start_date:    起始日期 YYYYMMDD（可早至 2016 年，取决于 CSV 覆盖范围）
      end_date:      结束日期 YYYYMMDD
      progress_cb:   可选回调 progress_cb(done, total, current_date)；
                    返回真值表示请求取消扫描，函数立即返回 {'cancelled': True}
      data_dir:      stock_history_data 目录（默认项目内 stock_history_data）
      workers:       并行进程数（按自然月分块并行；1 = 串行，适合 Web 任务里带进度回调）

    返回：
      [{'ts_code', 'stock_name', 'trade_date', 'strategy'}, ...]
      或 {'error': '...'} 或 {'cancelled': True}
    """
    reg = STRATEGY_REGISTRY.get(strategy_name)
    if not reg:
        return {'error': f'未注册的策略: {strategy_name}'}

    trade_dates = get_trade_dates(start_date, end_date)
    if not trade_dates:
        return {'error': f'日期范围内无交易日: {start_date}~{end_date}'}

    feed = TrainMarketData(data_dir or TRAIN_DIR)
    lookback_days = max(int(reg['min_lookback']), MIN_LOOKBACK_DAYS)
    source = ('stock_history_data CSV（2016 至今）+ stock_daily_t 覆盖'
              if feed.available else '仅 stock_daily_t（未找到 stock_history_data 目录）')
    print(f"📊 扫描策略 [{strategy_name}] {start_date} ~ {end_date}，共 {len(trade_dates)} 个交易日")
    print(f"  行情数据源: {source}")
    print(f"  回看窗口: {lookback_days} 个交易日")

    # 按自然月分块：每块加载「回看期 + 本月」行情，避免全历史驻留内存
    tasks = []
    for ym, month_dates in _group_by_month(trade_dates):
        load_start = int((datetime.strptime(month_dates[0], '%Y%m%d')
                          - timedelta(days=int(lookback_days * 1.8))).strftime('%Y%m%d'))
        tasks.append((strategy_name, month_dates, load_start, int(month_dates[-1]),
                      data_dir or TRAIN_DIR, lookback_days))

    total = len(trade_dates)
    done = 0
    all_records = []

    # 并行：按自然月分块跑进程池（每次只回传选股结果，不回传行情）
    if workers and workers > 1 and len(tasks) > 1:
        from concurrent.futures import ProcessPoolExecutor
        print(f"  并行进程: {workers}（{len(tasks)} 个自然月分块）")
        with ProcessPoolExecutor(max_workers=workers) as pool:
            for task, chunk_records in zip(tasks, pool.map(_scan_month_task, tasks)):
                all_records.extend(chunk_records)
                done += len(task[1])
                if progress_cb and bool(progress_cb(done, total, task[1][-1])):
                    print(f"  ⛔ 扫描已被取消，已扫描 {done}/{total}")
                    return {'cancelled': True}
                print(f"  进度: {done}/{total}（块 {task[1][-1][:6]}），累计选股{len(all_records)} 条")
        print(f"  ✅ 扫描完成，共 {len(all_records)} 条选股记录")
        return all_records

    conn = get_mysql_connection()
    name_map = {}
    if conn:
        try:
            with conn.cursor() as cur:
                name_map = _stock_name_map(cur)
        except Exception:
            name_map = {}

    try:
        for (_, month_dates, load_start, chunk_end, _, _) in tasks:
            if conn:
                with conn.cursor() as cur:
                    window_df = _load_window(feed, cur, load_start, chunk_end, name_map)
            else:
                window_df = _load_window(feed, None, load_start, chunk_end, name_map)

            if window_df.empty:
                print(f"  ⚠️ {chunk_end} 所在月份无行情数据，跳过 {len(month_dates)} 个交易日")
                done += len(month_dates)
                continue

            for d in month_dates:
                # 切片：只保留 lookback 窗口内、且不晚于当日的数据（模拟"当日收盘执行"）
                slice_df = _slice_for_date(window_df, load_start, d, lookback_days)
                if not slice_df.empty:
                    for q in _call_analyze(strategy_name, slice_df, d):
                        all_records.append({
                            'ts_code': q['ts_code'],
                            'stock_name': q.get('stock_name') or name_map.get(q['ts_code'], ''),
                            'trade_date': d,
                            'strategy': strategy_name,
                        })

                done += 1
                if progress_cb and bool(progress_cb(done, total, d)):
                    print(f"  ⛔ 扫描已被取消，停止于 {d}，已扫描 {done}/{total}")
                    return {'cancelled': True}
                if done % 10 == 0 or done == total:
                    print(f"  进度: {done}/{total}，当前日 {d}，累计选股{len(all_records)} 条")
    finally:
        if conn:
            close_connection(conn)

    print(f"  ✅ 扫描完成，共 {len(all_records)} 条选股记录")
    return all_records


def scan_multiple(strategy_names, start_date, end_date, progress_cb=None):
    """批量扫描多个策略，合并去重后返回。"""
    all_records = []
    for name in strategy_names:
        result = scan_strategy(name, start_date, end_date, progress_cb)
        if isinstance(result, dict) and result.get('error'):
            print(f"⚠️ {name}: {result['error']}")
            continue
        all_records.extend(result)
    # 去重（同一 ts_code + trade_date + strategy 只保留一条）
    seen = set()
    deduped = []
    for r in all_records:
        key = (r['ts_code'], r['trade_date'], r['strategy'])
        if key not in seen:
            seen.add(key)
            deduped.append(r)
    return deduped


def available_strategies():
    """返回已注册的策略列表。"""
    return list(STRATEGY_REGISTRY.keys())


if __name__ == '__main__':
    import argparse
    ap = argparse.ArgumentParser(description='策略回测扫描器（历史数据源：stock_history_data CSV）')
    ap.add_argument('--strategy', help='策略名，如 "120日新高选股策略"')
    ap.add_argument('--start', help='起始日期 YYYYMMDD（可早至 2016 年）')
    ap.add_argument('--end', help='结束日期 YYYYMMDD')
    ap.add_argument('--data-dir', default=None, help='stock_history_data 目录，默认项目内')
    ap.add_argument('--workers', type=int, default=1,
                    help='并行进程数（按自然月分块并行，默认 1；长区间建议 4~8）')
    ap.add_argument('--list', action='store_true', help='列出已注册策略')
    args = ap.parse_args()

    if args.list:
        print("已注册策略:")
        for name in available_strategies():
            print(f"  - {name}")
        sys.exit(0)

    if not (args.strategy and args.start and args.end):
        ap.error('--strategy / --start / --end 均为必填（或用 --list 查看策略）')

    result = scan_strategy(args.strategy, args.start, args.end,
                           data_dir=args.data_dir, workers=args.workers)
    if isinstance(result, dict) and result.get('error'):
        print(f"❌ {result['error']}")
        sys.exit(1)
    print(f"\n共 {len(result)} 条选股记录")
    for r in result[:10]:
        print(f"  {r['trade_date']} {r['ts_code']} {r['stock_name']} [{r['strategy']}]")

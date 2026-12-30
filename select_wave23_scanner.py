#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
选股策略: 波浪理论2浪末/3浪初

wave23_scanner.py — 波浪理论 2浪末 / 3浪初 识别器
====================================================

选股条件（scan_db 入库，需全部满足）：
1. 数据：前复权日线取最近 60~120 根（不足 60 根不参与识别）。
2. 基础门槛：最新日总市值 100 亿 ~ 2000 亿；最新日成交额 > 5 亿；剔除 ST。
3. 结构：1 浪涨幅 ≥ 15%，1 浪 ≥ 10 个交易日（MIN_WAVE1_DAYS），
   2 浪 ≥ 5 个交易日（MIN_WAVE2_DAYS），2 浪回撤处于 0.382~0.786 且不跌破 P0。
4. 2 浪末综合评分 ≥ 65 分（价位/时间/量能/均线/MACD/KDJ）。
5. 入选状态（phase）：WAVE2_OBSERVE、WAVE2_END_SIGNAL、WAVE3_EARLY。
6. 最近 3 个交易日 MA5 斜率 > 0（MA5_最新 > MA5_3个交易日前）。
7. 最近交易日 |收盘价 - MA30| / MA30 < 10%（贴近 30 日均线）。
8. 排除：收盘跌破 P0（INVALID）、近 5 日曾收于 T1 上方但已跌回（FAILED_BREAKOUT）。
9. 选股结果写入 strategy_selected_stock_daily_t（策略名取 STRATEGY_NAME）。

依据框架（左侧圈区、右侧触发）：
  ① 波浪走势：1浪(低点P0→高点T1，涨幅≥阈值) → 2浪回调(回撤0.382~0.786，不破P0)
  ② 成交量：  2浪缩量阴跌 → 末端地量(5日均量≤1浪峰值的45%) → 3浪初放量突破(≥1.5倍5日均量)
  ③ 时间跨度：2浪时长≈1浪的0.618~1倍；常落在斐波那契时间窗口(21/34交易日)±4日
  ④ 均线/指标：2浪末 MACD底背离 + MA5上穿MA30 + KDJ超卖回升；3浪初站稳MA30
  ⑤ 证伪：    收盘跌破P0=计数错误；突破T1后3日内跌回=假突破(按2浪延长处理)

状态机输出（phase）：
  INVALID          收盘跌破2浪起点，波浪计数证伪
  NO_PATTERN       未检测到合格的 1浪-2浪 结构
  WAVE2_RUNNING    2浪进行中（评分不足，仅观察）
  WAVE2_OBSERVE    2浪末观察区（评分≥65，时间/价位/量能重合）
  WAVE2_END_SIGNAL 2浪末转折信号（观察区 + 放量阳线/MA5上穿MA30/MACD金叉）
  WAVE3_EARLY      3浪初确认（放量站上1浪高点T1）
  FAILED_BREAKOUT  假突破（近5日内曾收于T1上方但已跌回）

用法：
  python3 wave23_scanner.py demo                       # 合成数据自演示（两个阶段）
  python3 wave23_scanner.py file path/to/kline.csv     # 分析单个CSV
  python3 wave23_scanner.py dir  ./klines/             # 批量扫描目录下所有 *.csv
  python3 wave23_scanner.py ak   688213 --start 2025-06-01   # 可选：akshare 拉取（需已安装）
  python3 wave23_scanner.py db    [--limit 100] [--target 20261125]  # 从数据库扫描（新增）

CSV 格式（列名可小写，至少包含以下列，按日期升序）：
  date, open, high, low, close, volume
"""

import argparse
import glob
import os
import sys
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

# 项目根：若作为脚本直接运行，保证能 import 本项目公共模块
_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from module_mysql_connection import get_mysql_connection, close_connection
from module_insert_strategy_selected_record import record_selected_stocks

STRATEGY_NAME = "波浪理论2浪末/3浪初"   # 入库策略名（与 docstring 中的「选股策略」一致）
MIN_KLINES    = 60                 # 最少 K 线根数（波浪识别要求）
MAX_KLINES    = 120                # 最 多取最近 N 根（前复权）
MIN_TOTAL_MV_WAN  = 1_000_000      # 总市值下限 100 亿（单位：万元）
MAX_TOTAL_MV_WAN  = 20_000_000     # 总市值上限 2000 亿（单位：万元）
MIN_AMOUNT_YI     = 5.0            # 最新日成交额下限（亿元；stock_daily_t.amount 单位千元）
SELECT_PHASES = {"WAVE2_OBSERVE", "WAVE2_END_SIGNAL", "WAVE3_EARLY"}   # 入选状态
MA5_SLOPE_DAYS    = 3              # 入选附加条件：最近 N 日 MA5 斜率须 > 0
MA30_DEVIATION_MAX = 0.10          # 入选附加条件：|收盘 - MA30| / MA30 须小于该比例

# ---------------- 常量（阈值均可按品种波动性调整） ----------------
MIN_WAVE1_RISE   = 0.15      # 1浪最小涨幅 15%
MIN_WAVE1_DAYS   = 10        # 1浪最少交易日数（T1索引-P0索引）
MIN_WAVE2_DAYS   = 5         # 2浪最少交易日数（最新索引-T1索引）
RETRACE_CORE     = (0.50, 0.618)   # 核心回撤区（满分）
RETRACE_OK       = (0.382, 0.786)  # 合格回撤区（半分）
TIME_CORE        = (0.618, 1.0)    # 2浪/1浪 时长比核心区
FIB_WINDOWS      = (21, 34)        # 斐波那契时间窗口
FIB_TOL          = 4               # 窗口容差 ±4 个交易日
DILUTION_CORE    = 0.45            # 地量：5日均量 / 1浪峰值量 ≤ 45%
DILUTION_OK      = 0.60
BREAK_VOL_RATIO  = 1.5             # 突破日量 / 5日均量 ≥ 1.5
BREAK_PAD        = 0.002           # 突破判定缓冲 0.2%
PIVOT_K          = 3               # 枢轴检测窗口半径

PHASE_DESC = {
    "INVALID":          "计数证伪：收盘已跌破2浪起点",
    "NO_PATTERN":       "未检测到合格的1浪-2浪结构",
    "WAVE2_RUNNING":    "2浪进行中（评分不足，仅观察）",
    "WAVE2_OBSERVE":    "2浪末观察区（左侧圈区）",
    "WAVE2_END_SIGNAL": "2浪末转折信号（可开始小仓试错）",
    "WAVE3_EARLY":      "3浪初确认（右侧触发成立）",
    "FAILED_BREAKOUT":  "假突破（按2浪延长处理）",
}


# ================= 数据载入 =================
def _normalize_columns(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df.columns = [str(c).strip().lower() for c in df.columns]
    rename = {"vol": "volume", "amount": "amount"}
    df = df.rename(columns=rename)
    need = {"date", "open", "high", "low", "close", "volume"}
    miss = need - set(df.columns)
    if miss:
        raise ValueError(f"CSV 缺少必需列: {miss}，需要 {need}")
    df["date"] = pd.to_datetime(df["date"])
    for c in ("open", "high", "low", "close", "volume"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df = df.dropna(subset=["close", "volume"]).sort_values("date").reset_index(drop=True)
    return df


def load_csv(path: str) -> pd.DataFrame:
    # utf-8-sig 同时兼容带 BOM 与不带 BOM 的 UTF-8，统一读写编码避免 Windows 中文乱码
    return _normalize_columns(pd.read_csv(path, encoding="utf-8-sig"))


def fetch_akshare(code: str, start: str, end: str = None,
                  adjust: str = "qfq") -> pd.DataFrame:
    """可选依赖：akshare 拉取 A 股日线。"""
    try:
        import akshare as ak
    except ImportError:
        raise SystemExit("未安装 akshare：pip install akshare")
    df = ak.stock_zh_a_hist(symbol=code, period="daily",
                            start_date=start.replace("-", ""),
                            end_date=(end or "").replace("-", "") or "20991231",
                            adjust=adjust)
    df = df.rename(columns={"日期": "date", "开盘": "open", "最高": "high",
                            "最低": "low", "收盘": "close", "成交量": "volume"})
    return _normalize_columns(df)


# ================= 数据库扫描（新增） =================
def _latest_trade_date(cur) -> str:
    cur.execute("SELECT MAX(trade_date) AS d FROM stock_daily_t")
    row = cur.fetchone()
    return str(row["d"]) if row and row["d"] else datetime.now().strftime("%Y%m%d")


def scan_from_db(target_date: str = None, limit: int = 0) -> tuple:
    """从数据库扫描全市场符合市值/成交额门槛的股票，返回 (ts_code, stock_name, kline_df) 列表。

    前置过滤口径（与 select_xxx.py 统一）：
      - 总市值 100~2000 亿（stock_daily_basic_info_t.total_mv，万元）
      - 最新日成交额 ≥ 5 亿（stock_daily_t.amount，千元 → 元后比较）
      - 剔除 ST 股票
      - 取 MAX_KLINES 根前复权 K 线
    """
    conn = get_mysql_connection()
    if not conn:
        print("❌ 数据库连接失败")
        return [], target_date or datetime.now().strftime("%Y%m%d")

    try:
        cur = conn.cursor()
        latest = target_date or _latest_trade_date(cur)

        # 取候选池（按最新日市值+成交额过滤）
        query = """
            SELECT b.ts_code, i.stock_name, b.total_mv, d.amount
            FROM stock_daily_basic_info_t b
            JOIN stock_daily_t d
              ON b.ts_code = d.ts_code AND b.trade_date = d.trade_date
            LEFT JOIN stock_info_t i
              ON b.ts_code = i.ts_code COLLATE utf8mb4_unicode_ci
            WHERE b.trade_date = %s
              AND b.total_mv BETWEEN %s AND %s
              AND (d.amount * 1000) >= %s   -- amount 千元 -> 元
            ORDER BY b.total_mv DESC
        """
        cur.execute(query, (latest, MIN_TOTAL_MV_WAN, MAX_TOTAL_MV_WAN,
                            MIN_AMOUNT_YI * 1e8))
        pool = cur.fetchall()
        # 剔除 ST
        pool = [r for r in pool if not (r.get('stock_name') or '').upper().startswith('ST')]
        if limit > 0:
            pool = pool[:limit]
        print(f"📊 扫描目标日 {latest}  候选池 {len(pool)} 只 "
              f"(市值[{MIN_TOTAL_MV_WAN/1e4:.0f}亿, {MAX_TOTAL_MV_WAN/1e4:.0f}亿] "
              f"成交额≥{MIN_AMOUNT_YI}亿 排除ST)")

        results = []
        for idx, row in enumerate(pool, 1):
            ts_code = row['ts_code']
            stock_name = row.get('stock_name') or ts_code.split('.')[0]
            # 取 MAX_KLINES 根前复权日线
            cur.execute(
                "SELECT trade_date, open, high, low, close, vol, qfq_adj_factor "
                "FROM stock_daily_t WHERE ts_code = %s "
                "  AND qfq_adj_factor IS NOT NULL AND close > 0 "
                "ORDER BY trade_date DESC LIMIT %s",
                (ts_code, MAX_KLINES))
            rows = list(reversed(cur.fetchall()))
            if len(rows) < MIN_KLINES:
                continue
            # 前复权价 = close * qfq_adj_factor（已是相对最新日的复权）
            # open/high/low 也按同比例复权
            df = pd.DataFrame(rows)
            df['date'] = pd.to_datetime(df['trade_date'])
            qfq = df['qfq_adj_factor'].astype(float)
            for col in ('open', 'high', 'low', 'close'):
                df[col] = df[col].astype(float) * qfq
            df['volume'] = df['vol'].astype(float)  # 成交量不做复权
            df = df[['date', 'open', 'high', 'low', 'close', 'volume']].dropna()
            if len(df) < MIN_KLINES:
                continue
            results.append((ts_code, stock_name, df))
            if idx % 50 == 0 or idx == len(pool):
                print(f"  [{idx}/{len(pool)}] 已取 {len(results)} 只有效K线")
        print(f"✅ 有效 K 线 {len(results)} / 候选 {len(pool)}")
        return results, latest
    except Exception as e:
        print(f"❌ 数据库扫描失败: {e}")
        import traceback; traceback.print_exc()
        return [], target_date or latest
    finally:
        close_connection(conn)


# ================= 指标计算 =================
def add_indicators(df: pd.DataFrame) -> pd.DataFrame:
    c, v = df["close"], df["volume"]
    df = df.copy()
    df["ma5"] = c.rolling(5).mean()
    df["ma30"] = c.rolling(30).mean()
    df["vol5"] = v.rolling(5).mean()
    ema12 = c.ewm(span=12, adjust=False).mean()
    ema26 = c.ewm(span=26, adjust=False).mean()
    df["dif"] = ema12 - ema26
    df["dea"] = df["dif"].ewm(span=9, adjust=False).mean()
    df["macd"] = 2 * (df["dif"] - df["dea"])          # 柱体
    low_min = c.rolling(9, min_periods=1).min()
    high_max = c.rolling(9, min_periods=1).max()
    rsv = (c - low_min) / (high_max - low_min).replace(0, np.nan) * 100
    df["kdj_j"] = 3 * rsv.ewm(com=2).mean() - 2 * rsv.ewm(com=2).mean().ewm(com=2).mean()
    df["pct_chg"] = c.pct_change() * 100
    return df


# ================= 枢轴检测 =================
def find_pivots(df: pd.DataFrame, k: int = PIVOT_K):
    """返回 (pivot_lows, pivot_highs)，元素为 (iloc索引, 价格)。"""
    lows, highs = df["low"].values, df["high"].values
    n = len(df)
    pl, ph = [], []
    for i in range(k, n - k):
        if lows[i] == lows[i - k:i + k + 1].min():
            pl.append((i, lows[i]))
        if highs[i] == highs[i - k:i + k + 1].max():
            ph.append((i, highs[i]))
    return pl, ph


# ================= 主分析 =================
def analyze(df: pd.DataFrame, name: str = "",
            min_rise: float = MIN_WAVE1_RISE) -> dict:
    df = add_indicators(df)
    n = len(df)
    res = {"name": name or "未命名", "bars": n,
           "phase": "NO_PATTERN", "score": None, "checklist": {},
           "detail": {}, "events": []}
    if n < 60:
        res["detail"]["note"] = "K线数量不足 60 根，无法分析"
        return res

    pl, ph = find_pivots(df)
    last_close = float(df["close"].iloc[-1])

    # ---- 候选 1 浪：枢轴低点 P0 -> 其后最近枢轴高点 T1，且涨幅达标 ----
    candidates = []
    hi_iter = list(ph)
    for p0_idx, p0_low in pl:
        t1 = next(((i, h) for i, h in hi_iter
                       if i - p0_idx >= MIN_WAVE1_DAYS), None)
        if not t1:
            continue
        t1_idx, t1_high = t1
        rise = t1_high / p0_low - 1
        if rise < min_rise or t1_idx >= n - MIN_WAVE2_DAYS:
            continue
        # T1 必须是 P0 到 T1 之间的最高枢轴高点：否则说明真正的波段顶更早，
        # 当前 T1 只是下跌途中的反弹高点（如 12-10），应剔除该候选
        if any(h > t1_high for i, h in hi_iter if p0_idx < i <= t1_idx):
            continue
        candidates.append((p0_idx, p0_low, t1_idx, t1_high, rise))
    if not candidates:
        return res
    # 剔除假顶后取最近（P0 最靠后）的一组，保证识别的是当前波段而非更早的历史波段
    p0_idx, p0, t1_idx, t1, rise = candidates[-1]

    # ---- 2 浪区间：T1 之后至今 ----
    seg = df.iloc[t1_idx + 1:]
    if len(seg) < 3:
        return res
    t2_idx = int(seg["low"].idxmin())          # 2浪最低点（暂定，可为当前进行中）
    t2 = float(df["low"].iloc[t2_idx])
    len1 = t1_idx - p0_idx                     # 1浪时长
    len2 = n - 1 - t1_idx                      # 2浪时长（截至最新一根）

    amp1 = t1 - p0
    retrace = (t1 - t2) / amp1 if amp1 > 0 else 0.0

    res["detail"].update({
        "p0_date": str(df["date"].iloc[p0_idx].date()), "p0": round(p0, 2),
        "t1_date": str(df["date"].iloc[t1_idx].date()), "t1": round(t1, 2),
        "t2_date": str(df["date"].iloc[t2_idx].date()), "t2": round(t2, 2),
        "wave1_rise": round(rise * 100, 1), "retrace": round(retrace, 3),
        "len1": len1, "len2": len2,
        "last_close": round(last_close, 2),
    })
    ck = res["checklist"]

    # ================= 证伪 & 突破判定（最高优先级） =================
    if last_close < p0:
        res["phase"] = "INVALID"
        ck["收盘低于2浪起点P0"] = True
        res["detail"]["stop_note"] = f"收盘 {last_close:.2f} < P0 {p0:.2f}"
        return res
    ck["2浪未破P0(铁律)"] = True

    broke_mask = df["close"].iloc[t1_idx + 1:] > t1 * (1 + BREAK_PAD)
    if broke_mask.any():
        first_brk = int(broke_mask.values.argmax()) + t1_idx + 1
        res["detail"]["first_break_date"] = str(df["date"].iloc[first_brk].date())
        brk_vol = float(df["volume"].iloc[first_brk])
        brk_vol5 = float(df["vol5"].iloc[max(first_brk - 1, 0)])
        vol_ok = brk_vol5 > 0 and brk_vol / brk_vol5 >= BREAK_VOL_RATIO
        ck["突破日放量≥1.5倍"] = vol_ok
        if last_close > t1 * (1 + BREAK_PAD):
            res["phase"] = "WAVE3_EARLY"
            ck["收盘站上1浪高点T1"] = True
            above_tail = broke_mask.values[first_brk - t1_idx - 1:]
            held = 0
            for b in above_tail[::-1]:
                if b:
                    held += 1
                else:
                    break
            res["detail"]["held_days_above_t1"] = held
            # 3浪初附加条件
            last = df.iloc[-1]
            ck["MA5>MA30且收盘>MA30"] = bool(last["ma5"] > last["ma30"]
                                             and last["close"] > last["ma30"])
            slope3 = float(df["close"].iloc[-1] / df["close"].iloc[first_brk] - 1)
            slope1 = rise / max(len1, 1)
            ck["3浪初斜率≥1浪"] = slope3 / max((n - 1 - first_brk), 1) >= slope1
            return res
        # 曾突破但已跌回（近 5 日内）→ 假突破
        if n - 1 - first_brk <= 5:
            res["phase"] = "FAILED_BREAKOUT"
            ck["曾收于T1上方后跌回"] = True
            return res
        # 远期假突破 → 按 2浪延长 继续走观察逻辑
        res["events"].append("历史上曾假突破T1，按2浪延长处理")

    # ================= 2 浪末观察区评分（满分100） =================
    score = 0
    # ① 价位：回撤深度
    if RETRACE_CORE[0] <= retrace <= RETRACE_CORE[1]:
        score += 25; ck["回撤0.5~0.618核心区"] = True
    elif RETRACE_OK[0] <= retrace <= RETRACE_OK[1]:
        score += 15; ck["回撤0.382~0.786合格区"] = True
    else:
        ck["回撤0.382~0.786合格区"] = False

    # ② 时间：时长比 + 斐波那契窗口
    t_ratio = len2 / max(len1, 1)
    res["detail"]["time_ratio"] = round(t_ratio, 2)
    if TIME_CORE[0] <= t_ratio <= TIME_CORE[1]:
        score += 15; ck["时长比0.618~1.0"] = True
    elif 0.382 <= t_ratio <= 1.618:
        score += 8;  ck["时长比0.618~1.0"] = False
    else:
        ck["时长比0.618~1.0"] = False
    fib_hit = any(abs(len2 - w) <= FIB_TOL for w in FIB_WINDOWS)
    if fib_hit:
        score += 10
    ck["斐波那契时间窗口(21/34±4)"] = fib_hit

    # ③ 量能：地量
    vol_peak_w1 = float(df["volume"].iloc[p0_idx:t1_idx + 1].max())
    vol5_now = float(df["vol5"].iloc[-1])
    dilution = vol5_now / vol_peak_w1 if vol_peak_w1 > 0 else 1.0
    res["detail"]["vol5/1浪峰值"] = round(dilution, 2)
    if dilution <= DILUTION_CORE:
        score += 20; ck["地量≤45%"] = True
    elif dilution <= DILUTION_OK:
        score += 10; ck["地量≤45%"] = False
    else:
        ck["地量≤45%"] = False
    # 缩量阴跌：最近5日均量 < 前一阶段的均量
    ck["缩量阴跌"] = vol5_now < float(df["volume"].iloc[t1_idx:t2_idx + 1].mean()) * 0.8

    # ④ MACD 底背离：2浪内出现更低低点但 DIF 更高
    seg_lows = [(i, float(df["low"].iloc[i]), float(df["dif"].iloc[i]))
                for i, lo in pl if i > t1_idx]
    divergence = False
    for a in range(len(seg_lows) - 1):
        i1, lo1, d1 = seg_lows[a]
        for b in range(a + 1, len(seg_lows)):
            i2, lo2, d2 = seg_lows[b]
            if lo2 < lo1 and d2 > d1:
                divergence = True
    # 兜底：当前价接近2浪低点而 DIF 高于 T1 时的 DIF
    near_low = last_close < (t2 + (t1 - t2) * 0.15)
    if not divergence and near_low and float(df["dif"].iloc[-1]) > float(df["dif"].iloc[t1_idx]):
        divergence = True
    if divergence:
        score += 15
    ck["MACD底背离"] = divergence

    # ⑤ 均线：MA5 上穿 MA30 或走平金叉
    last = df.iloc[-1]
    prev = df.iloc[-2]
    golden_recent = any(df["ma5"].iloc[-i - 1] > df["ma30"].iloc[-i - 1] and
                        df["ma5"].iloc[-i - 2] <= df["ma30"].iloc[-i - 2]
                        for i in range(min(5, n - 31)))
    ma_state = bool(last["ma5"] > last["ma30"]) or golden_recent
    if ma_state:
        score += 10
    ck["MA5上穿/站上MA30"] = ma_state

    # ⑥ C浪动量衰减：近5日跌幅明显收窄
    r5 = float(df["close"].iloc[-1] / df["close"].iloc[-6] - 1) * 100
    r5p = float(df["close"].iloc[-6] / df["close"].iloc[-11] - 1) * 100
    decay = r5 > r5p and r5 > -1.5
    if decay:
        score += 5
    ck["下跌动量衰减"] = decay
    res["score"] = score

    # ================= 状态判定 =================
    vol_burst = (float(df["volume"].iloc[-1]) /
                 max(float(df["vol5"].iloc[-2]), 1) >= 1.8)
    yang = last["close"] > last["open"] and last["pct_chg"] > 2
    if score >= 65 and (vol_burst and yang):
        res["phase"] = "WAVE2_END_SIGNAL"
    elif score >= 65:
        res["phase"] = "WAVE2_OBSERVE"
    else:
        res["phase"] = "WAVE2_RUNNING"
    return res


# ================= 报告输出 =================
def print_report(r: dict) -> None:
    d, ck = r["detail"], r["checklist"]
    line = "=" * 64
    print(f"\n{line}\n◆ {r['name']}  （{r['bars']} 根K线）")
    print(f"  状态：{r['phase']}  ——  {PHASE_DESC.get(r['phase'], '')}")
    if r.get("score") is not None:
        print(f"  2浪末观察区评分：{r['score']}/100"
              f"   （≥65 触发观察区）")
    if not d:
        print(f"  {r['detail'].get('note', '')}")
        return
    print(f"  0点P0 {d['p0']}({d['p0_date']})  →  1浪顶T1 {d['t1']}({d['t1_date']})"
          f"  涨幅 {d['wave1_rise']}% / {d['len1']}根")
    print(f"  2浪低点T2 {d['t2']}({d['t2_date']})  回撤 {d['retrace']:.1%}"
          f"  / {d['len2']}根（时长比 {d.get('time_ratio', '-')}）")
    if r["phase"] in ("WAVE3_EARLY", "FAILED_BREAKOUT"):
        print(f"  突破日：{d.get('first_break_date', '-')}  连续站上T1天数："
              f"{d.get('held_days_above_t1', '-')}")
    marks = "  ".join(f"[{'✓' if v else '✗'}]{k}" for k, v in ck.items())
    print(f"  清单：{marks}")
    if r["events"]:
        print(f"  备注：{'；'.join(r['events'])}")
    if r["phase"] == "WAVE2_OBSERVE":
        trig = d["t1"] * (1 + BREAK_PAD)
        print(f"  >> 右侧触发位（突破买入参考）：{trig:.2f}"
              f"  止损参考：T2 {d['t2']} 或 P0 {d['p0']}")
    elif r["phase"] == "WAVE2_END_SIGNAL":
        print(f"  >> 次日确认信号：缩量回踩不破T2、再攻放量")
    elif r["phase"] == "WAVE3_EARLY":
        print(f"  >> 持仓纪律：跌破T1回落/跌破MA30减仓，收盘破P0清仓")


def print_summary(results):
    print("\n" + "=" * 64 + "\n◆ 批量扫描汇总")
    print(f"{'标的':<14}{'状态':<20}{'评分':>5}   回撤    时长比")
    for r in results:
        d = r["detail"]
        rt = f"{d['retrace']:.1%}" if "retrace" in d else "-"
        tr = str(d.get("time_ratio", "-"))
        sc = str(r["score"]) if r["score"] is not None else "-"
        print(f"{r['name']:<14}{r['phase']:<20}{sc:>5}   {rt:<7} {tr}")


# ================= 合成数据（演示） =================
def make_demo(bars: int = 100, seed: int = 7, to_csv: str = None) -> pd.DataFrame:
    """
    结构：0-24 盘整(10元) → 25-54 1浪(+32%,量温和放大)
          → 55-70 2浪主跌(回撤~0.63,量能阶梯萎缩) → 71-87 地量磨底(缩量横盘)
          → 88 放量突破T1 → 89-99 3浪上行
    """
    rng = np.random.default_rng(seed)
    close, vol = [], []
    base = 10.0
    for i in range(bars):
        if i < 25:                                   # 盘整
            c = base * (1 + rng.normal(0, 0.004))
            v = 100_000 * (1 + rng.normal(0, 0.10))
        elif i < 55:                                 # 1浪：10 → 13.2
            t = (i - 24) / 30
            c = base * (1 + 0.32 * t + rng.normal(0, 0.008))
            v = 100_000 * (1 + t * 0.9 + rng.normal(0, 0.12))
        elif i < 71:                                 # 2浪：13.2 → ~11.45（回撤~0.52）
            t = (i - 54) / 16
            c = 13.2 - 1.75 * t + rng.normal(0, 0.010)
            v = 95_000 * (1 - 0.70 * t) + rng.normal(0, 3_500)
        elif i < 88:                                 # 地量磨底 11.45~11.70
            c = 11.55 + 0.10 * np.sin((i - 70) / 4) + rng.normal(0, 0.008)
            v = 24_000 * (1 + rng.normal(0, 0.15))
        elif i == 88:                                # 放量突破 T1≈13.1
            c = 13.35
            v = 195_000
        else:                                        # 3浪上行
            c = 13.35 + (i - 88) * 0.13 + rng.normal(0, 0.010)
            v = 160_000 * (1 + rng.normal(0, 0.15))
        close.append(max(c, 1.0))
        vol.append(max(v, 1_000))
    close, vol = np.array(close), np.array(vol)
    open_ = np.r_[close[0], close[:-1]] * (1 + rng.normal(0, 0.003, bars))
    high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.006, bars)))
    low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.006, bars)))
    dates = pd.bdate_range("2026-01-05", periods=bars)
    df = pd.DataFrame({"date": dates, "open": open_, "high": high,
                       "low": low, "close": close, "volume": vol})
    if to_csv:
        os.makedirs(os.path.dirname(to_csv) or ".", exist_ok=True)
        df.to_csv(to_csv, index=False, encoding="utf-8-sig")
    return df


# ================= CLI =================
def main():
    ap = argparse.ArgumentParser(description="波浪理论 2浪末/3浪初 识别器")
    ap.add_argument("mode", choices=["demo", "file", "dir", "ak", "db"],
                    default="db", nargs="?",
                    help="扫描方式（默认 db：数据库全市场扫描）")
    ap.add_argument("target", nargs="?", help="CSV路径 / 目录 / 股票代码（ak 模式）")
    ap.add_argument("--start", default="20250101", help="akshare 起始日期")
    ap.add_argument("--end", default=None, help="akshare 结束日期")
    ap.add_argument("--limit", type=int, default=0,
                    help="db 模式下最多扫描多少只（0=全量，调试用）")
    ap.add_argument("--target-date", default=None,
                    help="db 模式下指定目标交易日 YYYYMMDD（默认最新日）")
    ap.add_argument("--no-db-insert", action="store_true",
                    help="db 模式只扫描打印，不写入 strategy_selected_stock_daily_t")
    args = ap.parse_args()

    if args.mode == "demo":
        # 阶段一：突破前（截到第 88 根）→ 应判观察区
        df_full = make_demo(100, to_csv="outputs/demo_wave23_full.csv")
        print("【演示A】截取突破前（第87根），模拟'正在盯盘'的时点：")
        print_report(analyze(df_full.iloc[:87].copy(), name="DEMO-观察时点"))
        # 阶段二：完整数据 → 应判 3浪初确认
        print("\n【演示B】完整序列（含放量突破）：")
        print_report(analyze(df_full, name="DEMO-完整"))
        return

    if args.mode == "db":
        run_db_scan(args)
        return

    frames = []
    if args.mode == "file":
        frames = [(os.path.splitext(os.path.basename(args.target))[0],
                   load_csv(args.target))]
    elif args.mode == "dir":
        files = sorted(glob.glob(os.path.join(args.target, "*.csv")))
        if not files:
            raise SystemExit(f"目录 {args.target} 下没有 CSV")
        frames = [(os.path.splitext(os.path.basename(f))[0], load_csv(f))
                  for f in files]
    elif args.mode == "ak":
        frames = [(args.target, fetch_akshare(args.target, args.start, args.end))]

    results = [analyze(df, name=nm) for nm, df in frames]
    for r in results:
        print_report(r)
    if len(results) > 1:
        print_summary(results)


def ma5_slope_positive(df) -> bool:
    """最近 MA5_SLOPE_DAYS 个交易日的 MA5 斜率 > 0（MA5_最新 > MA5_N日前）。"""
    closes = [float(x) for x in df['close'].tolist()]
    if len(closes) < 5 + MA5_SLOPE_DAYS:
        return False
    ma5_now = sum(closes[-5:]) / 5.0
    ma5_prev = sum(closes[-5 - MA5_SLOPE_DAYS:-MA5_SLOPE_DAYS]) / 5.0
    return ma5_now > ma5_prev


def ma30_deviation_ok(df) -> bool:
    """最近交易日收盘价相对 MA30 的偏离 < 10%（|close - MA30| / MA30）。"""
    closes = [float(x) for x in df['close'].tolist()]
    if len(closes) < 30:
        return False
    ma30 = sum(closes[-30:]) / 30.0
    if ma30 <= 0:
        return False
    return abs(closes[-1] - ma30) / ma30 < MA30_DEVIATION_MAX


def _kline_from_slice(group: pd.DataFrame) -> pd.DataFrame:
    """回测切片（按 ts_code 分组，trade_date 升序）→ 与 scan_from_db 相同的 K 线 DataFrame。

    前复权价 = 原价 × qfq_adj_factor，成交量用 vol（不做复权）；
    与实盘一致只取最近 MAX_KLINES 根。
    """
    g = group.tail(MAX_KLINES)
    qfq = pd.to_numeric(g["qfq_adj_factor"], errors="coerce").fillna(1.0)
    df = pd.DataFrame({"date": pd.to_datetime(g["trade_date"].astype(str))})
    for col in ("open", "high", "low", "close"):
        df[col] = pd.to_numeric(g[col], errors="coerce") * qfq.to_numpy()
    df["volume"] = pd.to_numeric(g["vol"], errors="coerce")
    return df.dropna().reset_index(drop=True)


def analyze_for_backtest(df: pd.DataFrame, target_date=None) -> list:
    """回测扫描入口：对行情切片逐只做波浪识别，返回入选股票（ts_code/stock_name）。

    入选口径与 run_db_scan 一致：phase ∈ SELECT_PHASES（WAVE2_OBSERVE /
    WAVE2_END_SIGNAL / WAVE3_EARLY）+ 最近 3 日 MA5 斜率 > 0 + 贴近 MA30（<10%）。
    scan_from_db 的候选池过滤（市值/成交额/ST）属于实盘取池口径，这里不重复。
    """
    if df is None or len(df) == 0:
        return []
    picks = []
    for ts_code, group in df.groupby("ts_code", sort=False):
        g = group.sort_values("trade_date")
        name = str(g["stock_name"].iloc[-1] or "") if "stock_name" in g.columns else ""
        if len(g) < MIN_KLINES:
            continue
        kline = _kline_from_slice(g)
        if len(kline) < MIN_KLINES:
            continue
        r = analyze(kline, name=name or ts_code)
        if r["phase"] not in SELECT_PHASES:
            continue
        if not ma5_slope_positive(kline) or not ma30_deviation_ok(kline):
            continue
        picks.append({"ts_code": ts_code, "stock_name": name})
    return picks


def run_db_scan(args):
    """数据库扫描主流程：全市场扫描 → 波浪分析 → 结果入库。"""
    frames, target_date = scan_from_db(
        target_date=args.target_date, limit=args.limit)
    if not frames:
        print("⚠️ 没有可分析的股票")
        return

    print(f"\n🔍 开始波浪分析（共 {len(frames)} 只）...")
    selected_rows = []
    total, picked, filtered_ma5, filtered_ma30 = 0, 0, 0, 0
    for i, (ts_code, stock_name, df) in enumerate(frames, 1):
        r = analyze(df, name=f"{stock_name}({ts_code})")
        total += 1
        if r["phase"] in SELECT_PHASES:
            if not ma5_slope_positive(df):
                filtered_ma5 += 1
                continue
            if not ma30_deviation_ok(df):
                filtered_ma30 += 1
                continue
            picked += 1
            selected_rows.append({
                'ts_code': ts_code,
                'stock_name': stock_name,
                'selected': 1,
            })
            d = r.get("detail", {})
            sc = r.get("score")
            print(f"  ✅ [{i}/{len(frames)}] {stock_name:<8}({ts_code}) "
                  f"phase={r['phase']:<16} score={sc or '-':>3}  "
                  f"retrace={d.get('retrace', '-')}")
        else:
            # 轻量输出（每 10 只打一行）
            if i % 10 == 0:
                print(f"  [{i}/{len(frames)}] ... 已入选 {picked}")

    print(f"\n📊 扫描完成：共 {total} 只，入选 {picked} 只，"
          f"因近{MA5_SLOPE_DAYS}日MA5斜率<=0 淘汰 {filtered_ma5} 只，"
          f"因|收盘-MA30|/MA30>={MA30_DEVIATION_MAX*100:g}% 淘汰 {filtered_ma30} 只 "
          f"({', '.join(sorted(SELECT_PHASES))})")

    if not args.no_db_insert and selected_rows:
        record_selected_stocks(STRATEGY_NAME, selected_rows, target_date)
    elif not selected_rows:
        print("ℹ️ 无符合条件的股票，跳过入库")
    else:
        print("ℹ️ --no-db-insert 未入库")


if __name__ == "__main__":
    main()

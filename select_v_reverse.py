#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
选股策略: V形反转三段形态选股

识别「缩量下跌触底 → 放量上涨 → 缩量回调」的 V 形反转走势（select_v_reverse.py）。

三段结构（核心算法保持不变）：
  第 1 段 缩量下跌 —— 30~100 个交易日，收盘整体向下、成交额后段低于前段，
                     跌幅 ≥ 5%
  第 2 段 放量上涨 —— 底部后 5~15 个交易日，涨幅 ≥ 8%，且涨过前 6 日收盘高点 1%，
                     上涨段均量为下跌段的 1.5 倍以上、单日峰值量 1.8 倍以上
  第 3 段 缩量回调 —— 峰值后 5~12 个交易日，回调 3%~18%，
                     回调段均量不超过上涨段的 0.8 倍，且不跌破下跌段最低点（含 2% 容差）

命中多个候选时按评分（跌幅 25 分 + 涨幅 30 分 + 放量 25 分 + 缩量 20 分）取最高一段。

数据源：本地 MySQL stock_daily_t（左连 stock_info_t 取股票名称）。
输出：打印过滤漏斗与评分前 N 名；结果写入 strategy_selected_stock_daily_t（便于回测），
      指定 --output 时另存 CSV。

示例：
    python select_v_reverse.py
    python select_v_reverse.py --as-of 20261231 --output candidates.csv
    python select_v_reverse.py --min-decline 0.08 --min-rise 0.10
"""

from __future__ import annotations

import argparse
import csv
import math
import os
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from module_mysql_connection import get_mysql_connection, close_connection
from module_insert_strategy_selected_record import record_selected_stocks

STRATEGY_NAME = "V形反转三段形态选股"
LOOKBACK_DAYS = 400       # 自然日读取窗口（约 260 个交易日，覆盖下跌+上涨+回调三段）
TOP_N = 50                # 入股的选股结果条数（按评分取前 N）
MIN_HISTORY = 60          # 每只股票最少交易日数


@dataclass(frozen=True)
class Bar:
    date: str
    code: str
    open: float
    close: float
    high: float
    low: float
    amount: float


@dataclass(frozen=True)
class PatternSignal:
    code: str
    as_of: str
    trough_date: str
    breakout_date: str
    peak_date: str
    decline_pct: float
    rise_pct: float
    pullback_pct: float
    decline_volume_ratio: float
    breakout_volume_ratio: float
    pullback_volume_ratio: float
    score: float
    reason: str


@dataclass(frozen=True)
class Params:
    # 阶段长度（交易日）
    decline_min_days: int = 30          # 下跌段最短交易日数（含起止日）
    decline_max_days: int = 100         # 下跌段最长交易日数，超过则不算同一波下跌
    breakout_min_days: int = 5          # 底部到峰值（放量上涨段）最短交易日数
    breakout_max_days: int = 15         # 底部到峰值最长交易日数，超过视为慢牛而非 V 形
    pullback_min_days: int = 5          # 峰值后回调段最短交易日数
    pullback_max_days: int = 12         # 峰值后回调段最长交易日数
    # 价格和成交额阈值
    min_decline_pct: float = 0.25       # 下跌段最小跌幅：段首收盘 → 段内最低价 ≥ 25%
    min_rise_pct: float = 0.20          # 底部收盘 → 峰值收盘的最小涨幅 ≥ 20%
    min_pullback_pct: float = 0.08     # 峰值收盘 → 最新收盘的最小回调幅度 ≥ 8%
    max_pullback_pct: float = 0.15      # 回调幅度上限，超过认为趋势已破坏
    decline_volume_ratio_max: float = 0.90   # 下跌段末 1/3 均量 ÷ 首 1/3 均量 ≤ 0.90（缩量下跌）
    breakout_volume_ratio_min: float = 1.50  # 上涨段均量 ÷ 下跌段均量 ≥ 1.50（放量上涨）
    breakout_day_volume_ratio_min: float = 1.80  # 上涨段单日最大成交额 ÷ 下跌段均量 ≥ 1.80（有放量长阳）
    pullback_volume_ratio_max: float = 0.80  # 回调段均量 ÷ 上涨段均量 ≤ 0.80（缩量回调）
    # 回调不能跌回底部附近，留出少量误差容忍度
    trough_breakdown_tolerance: float = -0.05  # 判定式为 回调最低价 >= 下跌段最低价 × (1 - 该值)；-0.05 表示回调低点须高出底部 5%（不得跌破）


# ---------------------------------------------------------------- 数据读取

def get_target_date() -> str:
    """取选股目标日：15 点前视为上一交易日（与其它 select_*.py 口径一致）。"""
    now = datetime.now()
    if 0 <= now.hour < 15:
        return (now - timedelta(days=1)).strftime('%Y%m%d')
    return now.strftime('%Y%m%d')


def read_stock_data(start_date: str, end_date: str) -> Tuple[Dict[str, List[Bar]], Dict[str, str], Optional[str]]:
    """从本地 MySQL 读取 [start_date, end_date] 全市场日线。

    返回 (按股票代码分组且按日期升序的 Bar 列表, 股票名称映射, 数据内最新交易日)。
    """
    conn = get_mysql_connection()
    if not conn:
        print("❌ 数据库连接失败")
        return {}, {}, None
    sql = """
        SELECT d.ts_code, d.trade_date, d.open, d.close, d.high, d.low, d.amount,
               i.stock_name
        FROM stock_daily_t d
        LEFT JOIN stock_info_t i ON i.ts_code = d.ts_code COLLATE utf8mb4_unicode_ci
        WHERE d.trade_date >= %s AND d.trade_date <= %s
        ORDER BY d.ts_code, d.trade_date
    """
    try:
        with conn.cursor() as cursor:
            cursor.execute(sql, (start_date, end_date))
            rows = cursor.fetchall()
        print(f"✅ 成功读取 {len(rows)} 条数据 ({start_date} ~ {end_date})")
    except Exception as e:
        print(f"❌ 查询数据失败: {e}")
        return {}, {}, None
    finally:
        close_connection(conn)

    grouped: Dict[str, List[Bar]] = {}
    name_map: Dict[str, str] = {}
    latest_date: Optional[str] = None
    for row in rows:
        try:
            values = [float(row[key]) for key in ("open", "close", "high", "low", "amount")]
            if not all(math.isfinite(value) for value in values) or values[-1] < 0:
                continue
            date = str(row["trade_date"])
            code = str(row["ts_code"])
            if not date or not code or values[1] <= 0 or values[3] <= 0:
                continue
            bar = Bar(date, code, *values)
        except (TypeError, ValueError):
            continue
        grouped.setdefault(bar.code, []).append(bar)
        if row.get("stock_name") and not name_map.get(bar.code):
            name_map[bar.code] = str(row["stock_name"])
        if latest_date is None or date > latest_date:
            latest_date = date
    return grouped, name_map, latest_date


# ---------------------------------------------------------------- 核心算法

def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def _safe_ratio(numerator: float, denominator: float) -> float:
    return numerator / denominator if denominator > 0 else math.inf


def _linear_slope(values: Sequence[float]) -> float:
    """返回对索引做最小二乘拟合后的斜率，空序列返回 0。"""
    n = len(values)
    if n < 2:
        return 0.0
    x_mean = (n - 1) / 2.0
    y_mean = _mean(values)
    denominator = sum((i - x_mean) ** 2 for i in range(n))
    return sum((i - x_mean) * (value - y_mean) for i, value in enumerate(values)) / denominator


def _decline_metrics(bars: Sequence[Bar], start: int, trough: int) -> Optional[Tuple[float, float, float]]:
    segment = bars[start : trough + 1]
    if len(segment) < 2:
        return None
    start_close = segment[0].close
    trough_low = min(bar.low for bar in segment)
    decline_pct = (start_close - trough_low) / start_close
    first_n = max(2, len(segment) // 3)
    last_n = max(2, len(segment) // 3)
    first_volume = _mean([bar.amount for bar in segment[:first_n]])
    last_volume = _mean([bar.amount for bar in segment[-last_n:]])
    volume_ratio = _safe_ratio(last_volume, first_volume)
    # 收盘价整体向下，成交额后段明显低于前段，才算“缩量下跌”。
    close_slope = _linear_slope([bar.close for bar in segment])
    if decline_pct <= 0 or close_slope >= 0 or volume_ratio > 1.0:
        return None
    return decline_pct, volume_ratio, _mean([bar.amount for bar in segment])


def _find_signal(bars: Sequence[Bar], code: str, params: Params) -> Optional[PatternSignal]:
    n = len(bars)
    minimum = params.decline_min_days + params.breakout_min_days + params.pullback_min_days + 1
    if n < minimum:
        return None

    latest = bars[-1]
    candidates: List[PatternSignal] = []
    # peak_idx 是放量上涨阶段的最后一天；其后的全部数据必须构成回调。
    peak_first = max(0, n - params.pullback_max_days - 1)
    peak_last = n - params.pullback_min_days - 1
    for peak_idx in range(peak_first, peak_last + 1):
        pullback = bars[peak_idx + 1 :]
        if not pullback:
            continue
        peak_close = bars[peak_idx].close
        latest_close = latest.close
        pullback_pct = (peak_close - latest_close) / peak_close
        if not (params.min_pullback_pct <= pullback_pct <= params.max_pullback_pct):
            continue
        # 放量上涨前的低点必须位于 peak 之前 breakout_max..breakout_min 天。
        trough_first = max(params.decline_min_days, peak_idx - params.breakout_max_days)
        trough_last = peak_idx - params.breakout_min_days
        for trough_idx in range(trough_first, trough_last + 1):
            breakout = bars[trough_idx + 1 : peak_idx + 1]
            if not (params.breakout_min_days <= len(breakout) <= params.breakout_max_days):
                continue
            trough_close = bars[trough_idx].close
            rise_pct = (peak_close - trough_close) / trough_close
            if rise_pct < params.min_rise_pct:
                continue
            prior_close_high = max(bar.close for bar in bars[max(0, trough_idx - 5) : trough_idx + 1])
            if peak_close < prior_close_high * 1.01:
                continue
            # 尝试不同下跌长度，允许底部前有 8~40 个交易日的筑底过程。
            for decline_len in range(params.decline_min_days, params.decline_max_days + 1):
                decline_start = trough_idx - decline_len + 1
                if decline_start < 0:
                    continue
                decline_info = _decline_metrics(bars, decline_start, trough_idx)
                if decline_info is None:
                    continue
                decline_pct, decline_vol_ratio, decline_avg_volume = decline_info
                if decline_pct < params.min_decline_pct or decline_vol_ratio > params.decline_volume_ratio_max:
                    continue
                breakout_avg_volume = _mean([bar.amount for bar in breakout])
                breakout_last_volume = max(bar.amount for bar in breakout)
                breakout_vol_ratio = _safe_ratio(breakout_avg_volume, decline_avg_volume)
                breakout_day_ratio = _safe_ratio(breakout_last_volume, decline_avg_volume)
                if breakout_vol_ratio < params.breakout_volume_ratio_min:
                    continue
                if breakout_day_ratio < params.breakout_day_volume_ratio_min:
                    continue
                pullback_avg_volume = _mean([bar.amount for bar in pullback])
                pullback_vol_ratio = _safe_ratio(pullback_avg_volume, breakout_avg_volume)
                if pullback_vol_ratio > params.pullback_volume_ratio_max:
                    continue
                trough_low = min(bar.low for bar in bars[decline_start : trough_idx + 1])
                if min(bar.low for bar in pullback) < trough_low * (1 - params.trough_breakdown_tolerance):
                    continue
                # 评分用于同一股票存在多个候选时选择最贴近图形的一段。
                score = (
                    min(decline_pct / 0.15, 1.0) * 25
                    + min(rise_pct / 0.30, 1.0) * 30
                    + min(breakout_vol_ratio / 3.0, 1.0) * 25
                    + min((1 - pullback_vol_ratio) / 0.6, 1.0) * 20
                )
                reason = (
                    f"下跌{decline_len}日缩量{decline_vol_ratio:.2f}倍，"
                    f"底部后上涨{len(breakout)}日/涨幅{rise_pct:.1%}，"
                    f"成交额{breakout_vol_ratio:.2f}倍；随后回调{len(pullback)}日，"
                    f"成交额缩至{pullback_vol_ratio:.2f}倍"
                )
                candidates.append(
                    PatternSignal(
                        code=code,
                        as_of=latest.date,
                        trough_date=bars[trough_idx].date,
                        breakout_date=breakout[0].date,
                        peak_date=bars[peak_idx].date,
                        decline_pct=decline_pct,
                        rise_pct=rise_pct,
                        pullback_pct=pullback_pct,
                        decline_volume_ratio=decline_vol_ratio,
                        breakout_volume_ratio=breakout_vol_ratio,
                        pullback_volume_ratio=pullback_vol_ratio,
                        score=score,
                        reason=reason,
                    )
                )
    return max(candidates, key=lambda item: item.score) if candidates else None


def select_patterns(grouped: Dict[str, List[Bar]], params: Params, min_history: int) -> List[PatternSignal]:
    signals = []
    for code, bars in grouped.items():
        if len(bars) < min_history:
            continue
        signal = _find_signal(bars, code, params)
        if signal is not None:
            signals.append(signal)
    return sorted(signals, key=lambda item: (-item.score, item.code))


# ---------------------------------------------------------------- 输出

def _signal_row(signal: PatternSignal) -> Dict[str, object]:
    return {
        "股票代码": signal.code,
        "最新日期": signal.as_of,
        "底部日期": signal.trough_date,
        "放量上涨起始日": signal.breakout_date,
        "上涨峰值日": signal.peak_date,
        "下跌幅度": f"{signal.decline_pct:.2%}",
        "上涨幅度": f"{signal.rise_pct:.2%}",
        "回调幅度": f"{signal.pullback_pct:.2%}",
        "下跌阶段成交额后前比": f"{signal.decline_volume_ratio:.2f}",
        "上涨阶段成交额/下跌阶段": f"{signal.breakout_volume_ratio:.2f}",
        "回调阶段成交额/上涨阶段": f"{signal.pullback_volume_ratio:.2f}",
        "评分": f"{signal.score:.1f}",
        "判定依据": signal.reason,
    }


def write_output(signals: Iterable[PatternSignal], output: Optional[str]) -> None:
    rows = [_signal_row(signal) for signal in signals]
    fieldnames = list(rows[0]) if rows else list(_signal_row(
        PatternSignal("", "", "", "", "", 0, 0, 0, 0, 0, 0, 0, "")
    ))
    if output:
        with Path(output).open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)
        print(f"识别到 {len(rows)} 只股票，结果已写入 {output}")
    else:
        writer = csv.DictWriter(sys.stdout, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


# ---------------------------------------------------------------- 主流程

def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--target-date", "--as-of", dest="as_of",
                        help="只使用不晚于该交易日的数据（YYYYMMDD），默认取最近交易日")
    parser.add_argument("--output", help="输出 CSV 文件；不指定则只在终端打印")
    parser.add_argument("--min-history", type=int, default=MIN_HISTORY, help="每只股票最少交易日数，默认 60")
    parser.add_argument("--min-decline", type=float, default=0.05, help="下跌阶段最小跌幅，默认 0.05")
    parser.add_argument("--min-rise", type=float, default=0.08, help="放量上涨最小涨幅，默认 0.08")
    parser.add_argument("--min-pullback", type=float, default=0.03, help="回调最小跌幅，默认 0.03")
    parser.add_argument("--max-pullback", type=float, default=0.18, help="回调最大跌幅，默认 0.18")
    parser.add_argument("--breakout-volume", type=float, default=1.50, help="上涨阶段/下跌阶段成交额下限，默认 1.50")
    parser.add_argument("--pullback-volume", type=float, default=0.80, help="回调/上涨阶段成交额上限，默认 0.80")
    parser.add_argument("--top", type=int, default=TOP_N, help="入股的选股结果条数（按评分前 N），默认 50")
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    if args.min_history < 1 or args.max_pullback < args.min_pullback:
        print("参数错误：请检查 --min-history、--min-pullback、--max-pullback", file=sys.stderr)
        return 2
    params = Params(
        min_decline_pct=args.min_decline,
        min_rise_pct=args.min_rise,
        min_pullback_pct=args.min_pullback,
        max_pullback_pct=args.max_pullback,
        breakout_volume_ratio_min=args.breakout_volume,
        pullback_volume_ratio_max=args.pullback_volume,
    )

    target_date = (args.as_of or get_target_date()).replace('-', '')
    start_date = (datetime.strptime(target_date, '%Y%m%d')
                  - timedelta(days=LOOKBACK_DAYS)).strftime('%Y%m%d')
    print("=" * 80)
    print(f"🌊 {STRATEGY_NAME} — 目标日期 {target_date}")
    print(f"   三段结构：缩量下跌 → 放量上涨 → 缩量回调（评分取最贴近的一段）")
    print(f"   门槛：下跌≥{args.min_decline:.1%} | 上涨≥{args.min_rise:.1%} | "
          f"回调{args.min_pullback:.1%}~{args.max_pullback:.1%} | "
          f"上涨量比≥{args.breakout_volume:g} | 回调量比≤{args.pullback_volume:g}")
    print("=" * 80)

    grouped, name_map, latest_date = read_stock_data(start_date, target_date)
    if not grouped:
        print("❌ 未获取到数据，退出")
        return 1

    valid = sum(1 for bars in grouped.values() if len(bars) >= args.min_history)
    signals = select_patterns(grouped, params, args.min_history)

    # ---------- 漏斗 ----------
    print("\n" + "=" * 72)
    print(f"  股票总数: {len(grouped)}")
    print(f"  - 交易日不足 {args.min_history} 日: {len(grouped) - valid}")
    print(f"  - 成交额缺失/形态不匹配: {valid - len(signals)}")
    print("-" * 72)
    print(f"  入选: {len(signals)}（按评分降序）")
    print("=" * 72)

    if not signals:
        print("⚠️ 未识别到符合条件的形态")
        # 当天无选股结果时清除该策略旧记录，避免页面/回测展示过时结果
        record_selected_stocks(STRATEGY_NAME, [], latest_date or target_date)
        return 0

    # 选股结果入库（便于回测，取评分前 N）
    record_selected_stocks(
        STRATEGY_NAME,
        [{'ts_code': s.code, 'selected': 1} for s in signals[:args.top]],
        latest_date or target_date)

    print(f"\n🔥 {STRATEGY_NAME} 前{min(args.top, len(signals))}：")
    for i, s in enumerate(signals[:args.top], 1):
        name = name_map.get(s.code) or ''
        print(f"{i:>2}. {s.code:<11} {name:<7} "
              f"评分{s.score:.1f} 下跌{s.decline_pct:.1%} 上涨{s.rise_pct:.1%} "
              f"回调{s.pullback_pct:.1%} [{s.reason}]")

    write_output(signals[:args.top], args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

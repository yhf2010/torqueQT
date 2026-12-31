#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
选股策略：5日均线 + 成交量节奏 相似度选股
================================================================
输入模板股票代码、开始日期、结束日期、相似度排名 N，扫描 stock_daily_t 全市场，
计算每只股票与模板股票在选定日期范围内的相似度，按倒序返回前 N 只的
股票代码、名称和相似度得分。

综合相似度 = 5日均线相似度 × 0.4 + 30日均线相似度 × 0.2 + 成交量走势相似度 × 0.4
最终相似度 = 上述综合相似度 × 0.6 + MA30角度相似度 × 0.4
  - MA30角度相似度：区间两端 MA30 连线与横轴的夹角（与 K线图「+测斜率」同口径），
      先对同批候选做截面 z 标准化，夹角相似度 = exp(−|Δz| / 2)，角度不可算时取中性 0.5
  - 5日均线相似度：来自 module_ma5_similarity_compare.py
  - 结构惩罚（最近一个交易日，可叠加，每条 -5%）：
      目标 MA5>MA30 而候选 MA5<MA30；目标 close>MA30 而候选 close<MA30
      归一化 MA5 曲线相关 / DTW 形状 / MA5 收益率相关 / 斜率拐头 / MA5-MA20 状态
  - 30日均线相似度：复用同一套均线指标（曲线相关 / DTW 形状 / 收益率相关 /
      斜率拐头），在 MA30 上计算，刻画中期趋势形态是否同步
  - 成交量节奏相似度：来自 module_volume_rhythm_compare.py
      量能对数Z分 / 量比VR / DTW 形状 / 方向一致率 / 放缩量状态 Kappa
两个子分均已剔除绝对价位与成交量级差异，且各自在模板打分日历上逐日对齐；
全市场面板一次性取数（含均线/均量预热段），候选与模板的打分口径与两个
成对比较模块完全一致。

输出：
  - 控制台打印相似度排名（模板置顶）
  - 选股结果写 strategy_selected_stock_daily_t（含相似度、行业分类，便于回测）

用法：
  python3 find_ma5_shape_similar.py 688213.SH --start 20260101 --end 20260630 --top 10
  python3 find_ma5_shape_similar.py 思特威 --start 2026-01-01 --end 2026-06-30
（模板股票可填 6 位代码、带后缀代码或股票名称）

作为模块调用：
  from find_ma5_shape_similar import find_similar_ma5
  rows = find_similar_ma5('688213.SH', '20260101', '20260630', top_n=10)
"""

import argparse
import os
import re
import sys
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from module_mysql_connection import get_mysql_connection, close_connection
from module_insert_strategy_selected_record import record_selected_stocks
import module_ma5_similarity_compare as mam
import module_volume_rhythm_compare as vrm
import module_similarity_score_adjust as msa


# ---------- 常量 ----------
WEIGHT_MA5 = 0.4                    # 5日均线相似度权重
WEIGHT_MA30 = 0.2                   # 30日均线相似度权重
WEIGHT_VOLUME = 0.4                 # 成交量走势相似度权重
MA_FAST = mam.DEFAULT_FAST          # 快线周期 5
MA_SLOW = mam.DEFAULT_SLOW          # 慢线周期 20（多空状态 / 金叉死叉）
MA30 = 30                           # 中期均线周期（MA30 相似度）
VOL_MA = vrm.DEFAULT_MA             # 量比/对数Z分滚动窗口 20
DEFAULT_TOP_N = 10
W_SHAPE, W_ANGLE = 0.60, 0.40       # 最终相似度 = 原形态综合分×60% + MA30角度相似×40%

STRATEGY_NAME = '5日均线相似选股'


# ---------- 数据读取（全市场面板，一次取数含预热段） ----------

def _norm_date(d: str) -> str:
    return str(d).replace("-", "").strip()


# ---------- 标的解析（原 module_cosine_vol_price_similar.py，已并入本文件） ----------

def infer_suffix(code):
    """6 位代码推断交易所后缀：6/9 -> SH，4/8 -> BJ，其余 -> SZ。"""
    if code.startswith(("6", "9")):
        return "SH"
    if code.startswith(("4", "8")):
        return "BJ"
    return "SZ"


def resolve_target(key, conn):
    """解析输入 -> (ts_code, stock_name, industry)"""
    key = str(key).strip()
    cur = conn.cursor()

    if "." in key:
        code, suf = key.split(".", 1)
        suf = suf.upper()
        if suf not in ("SH", "SZ", "BJ"):
            raise ValueError("后缀只支持 .SZ / .SH / .BJ，收到：.%s" % suf)
        ts_code = "%s.%s" % (code.strip(), suf)
        cur.execute("SELECT ts_code, stock_name, industry FROM stock_info_t WHERE ts_code=%s", (ts_code,))
        row = cur.fetchone()
        if row:
            return row["ts_code"], row["stock_name"], row["industry"]
        raise ValueError("库中找不到代码 %s（stock_info_t 无此记录）" % ts_code)

    if key.isdigit() and len(key) == 6:
        ts_code = "%s.%s" % (key, infer_suffix(key))
        cur.execute("SELECT ts_code, stock_name, industry FROM stock_info_t WHERE ts_code=%s", (ts_code,))
        row = cur.fetchone()
        if row:
            return row["ts_code"], row["stock_name"], row["industry"]
        raise ValueError("库中找不到代码 %s（推断为 %s）" % (key, ts_code))

    clean = key.replace(" ", "").upper()
    for pattern in (clean, clean + "%", "%" + clean + "%"):
        cur.execute(
            "SELECT ts_code, stock_name, industry FROM stock_info_t "
            "WHERE UPPER(REPLACE(stock_name,' ','')) LIKE %s ORDER BY ts_code LIMIT 10",
            (pattern,),
        )
        rows = cur.fetchall()
        if len(rows) == 1:
            r = rows[0]
            return r["ts_code"], r["stock_name"], r["industry"]
        if len(rows) > 1:
            raise ValueError("名称不唯一：%s" % "、".join("%s(%s)" % (r["stock_name"], r["ts_code"]) for r in rows))
    raise ValueError("找不到标的：%s" % key)


def _resolve_template_code(value: str) -> str:
    """模板股票输入（带后缀代码 / 6位代码 / 股票名称）→ ts_code。

    名称解析复用本文件的 resolve_target；多只同名时抛 ValueError。
    """
    key = (value or "").strip()
    if not key:
        raise ValueError("缺少模板股票代码或名称")
    if re.fullmatch(r"\d{6}\.(?:SH|SZ|BJ)", key.upper()):
        return key.upper()
    conn = get_mysql_connection()
    if not conn:
        raise RuntimeError("数据库连接失败")
    try:
        return resolve_target(key, conn)[0]
    finally:
        close_connection(conn)


def _seed_start(start: str) -> str:
    """预热自然日：同时满足慢线 MA20、MA30 与成交量窗口 MA20 的滚动种子需求。"""
    seed_days = max(MA30 * 2 + 15, MA_SLOW * 2 + 15, VOL_MA * 2 + 15)
    return (datetime.strptime(start, "%Y%m%d") - timedelta(days=seed_days)).strftime("%Y%m%d")


def load_market_panel(template_code: str, start: str, end: str
                      ) -> Tuple[List[str], Dict[str, pd.DataFrame], Dict[str, str]]:
    """一次性读取全市场 [seed, end] 的 close/vol 与股票名称。

    返回 (template_dates, grouped, name_map)：
      template_dates —— 模板股票在 [start,end] 内有行情的交易日（升序，打分日历）
      grouped        —— {ts_code: DataFrame(trade_date, close, vol)}（含预热段）
      name_map       —— {ts_code: stock_name}
    """
    seed = _seed_start(start)
    conn = get_mysql_connection()
    if not conn:
        raise RuntimeError("数据库连接失败")
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT DISTINCT trade_date FROM stock_daily_t
                WHERE ts_code = %s AND trade_date >= %s AND trade_date <= %s
                ORDER BY trade_date
            """, (template_code, start, end))
            template_dates = [r["trade_date"] for r in cur.fetchall()]
            if not template_dates:
                raise RuntimeError(f"模板股票 {template_code} 在 {start}~{end} 内无行情数据")

            cur.execute("""
                SELECT d.ts_code, d.trade_date, d.close, d.vol, i.stock_name
                FROM stock_daily_t d
                LEFT JOIN stock_info_t i
                  ON d.ts_code = i.ts_code COLLATE utf8mb4_unicode_ci
                WHERE d.trade_date >= %s AND d.trade_date <= %s
                  AND (d.ts_code LIKE '%%.SH' OR d.ts_code LIKE '%%.SZ')
                ORDER BY d.ts_code, d.trade_date
            """, (seed, end))
            rows = cur.fetchall()
    finally:
        close_connection(conn)

    df = pd.DataFrame(rows)
    if df.empty:
        raise RuntimeError(f"stock_daily_t 在 {seed}~{end} 内无数据")
    df["close"] = pd.to_numeric(df["close"], errors="coerce")
    df["vol"] = pd.to_numeric(df["vol"], errors="coerce")

    name_map = (df.dropna(subset=["stock_name"])
                  .drop_duplicates("ts_code")
                  .set_index("ts_code")["stock_name"].to_dict())
    grouped = {code: g[["trade_date", "close", "vol"]].reset_index(drop=True)
               for code, g in df.groupby("ts_code", sort=False)}
    return template_dates, grouped, name_map


# ---------- 模板特征（两只子模块口径，只构造一次） ----------

def build_template_features(g: pd.DataFrame, dates: List[str]) -> Dict[str, np.ndarray]:
    """在模板自身交易日上算 MA5/MA20/MA30 与量能节奏（含预热滚动），再按打分日历对齐。"""
    ma_df = (mam.compute_mas(g[["trade_date", "close"]], MA_FAST, MA_SLOW)
             .set_index("trade_date").reindex(dates))
    # MA30（中期均线）额外计算
    ma30_series = g[["trade_date", "close"]].copy()
    ma30_series["ma30"] = ma30_series["close"].rolling(MA30, min_periods=MA30).mean()
    ma30_series = ma30_series.set_index("trade_date").reindex(dates)["ma30"]
    nz = mam.normalize_ma(ma_df[f"ma{MA_FAST}"])
    nz30 = mam.normalize_ma(ma30_series)
    vol_df = (vrm.build_rhythm(g["vol"], g["trade_date"], VOL_MA)
              .set_index("trade_date").reindex(dates))
    return {
        "ma_fast": ma_df[f"ma{MA_FAST}"].values,
        "ma_slow": ma_df[f"ma{MA_SLOW}"].values,
        "ma_rebase": nz["rebase"].values,
        "ma_z": nz["zscore"].values,
        "ma_ret": nz["return"].values,
        "ma_state": mam.ma_state(ma_df[f"ma{MA_FAST}"], ma_df[f"ma{MA_SLOW}"]),
        "ma30": ma30_series.values,
        "ma30_rebase": nz30["rebase"].values,
        "ma30_z": nz30["zscore"].values,
        "ma30_ret": nz30["return"].values,
        "vol_z": vol_df["z"].values,
        "vol_vr": vol_df["vr"].values,
        "vol_state": vol_df["state"].values,
    }


# ---------- 候选打分（复用两个模块的纯计算函数） ----------

def _slope_agreement(a: np.ndarray, b: np.ndarray) -> float:
    """压缩到共同有效段后的均线斜率方向一致率（与 mam.slope_agreement 同口径）。"""
    sa, sb = np.sign(np.diff(a)), np.sign(np.diff(b))
    msk = (sa != 0) & (sb != 0)
    return float((sa[msk] == sb[msk]).mean()) if msk.sum() else float("nan")


def score_candidate(g: pd.DataFrame,
                    dates: List[str],
                    tpl: Dict[str, np.ndarray]) -> Optional[Dict[str, float]]:
    """计算单只候选的 MA5/MA30/成交量节奏相似度与综合分；样本不足返回 None。"""
    # —— 均线侧 ——
    ma_df = (mam.compute_mas(g[["trade_date", "close"]], MA_FAST, MA_SLOW)
             .set_index("trade_date").reindex(dates))
    # —— MA30 ——
    ma30_series = g[["trade_date", "close"]].copy()
    ma30_series["ma30"] = ma30_series["close"].rolling(MA30, min_periods=MA30).mean()
    ma30_series = ma30_series.set_index("trade_date").reindex(dates)["ma30"]
    # —— 量能侧 ——
    vol_df = (vrm.build_rhythm(g["vol"], g["trade_date"], VOL_MA)
              .set_index("trade_date").reindex(dates))

    fast_b, slow_b = ma_df[f"ma{MA_FAST}"].values, ma_df[f"ma{MA_SLOW}"].values
    ma30_b = ma30_series.values
    vz_b, vr_b = vol_df["z"].values, vol_df["vr"].values

    # 共同有效掩码：两侧均线(含MA30) + 模板/候选量能Z分均可计算
    mask = (np.isfinite(tpl["ma_fast"]) & np.isfinite(fast_b)
            & np.isfinite(tpl["ma_slow"]) & np.isfinite(slow_b)
            & np.isfinite(tpl["ma30"]) & np.isfinite(ma30_b)
            & np.isfinite(tpl["vol_z"]) & np.isfinite(vz_b))
    overlap = int(mask.sum())
    n_tpl = len(dates)
    if (overlap < mam.MIN_OVERLAP_DAYS
            or overlap / n_tpl < mam.MIN_OVERLAP_RATIO):
        return None

    # ================= MA5 相似度指标（module_ma5_similarity_compare 口径） =================
    nz_b = mam.normalize_ma(ma_df[f"ma{MA_FAST}"])
    reb_b, z_b, ret_b = nz_b["rebase"].values, nz_b["zscore"].values, nz_b["return"].values
    band = max(3, int(mam.DTW_BAND_RATIO * overlap))

    ma_metrics: Dict[str, float] = {}
    ma_metrics["corr_rebase"] = mam.safe_corr(tpl["ma_rebase"][mask], reb_b[mask])
    ma_metrics["corr_zscore"] = mam.safe_corr(tpl["ma_z"][mask], z_b[mask])
    ma_metrics["corr_ma_return"] = mam.safe_corr(tpl["ma_ret"][mask], ret_b[mask])
    ma_metrics["dtw_similarity"], _ = mam.dtw_similarity(
        tpl["ma_z"][mask], z_b[mask], band)
    ma_metrics["slope_agreement"] = _slope_agreement(
        tpl["ma_fast"][mask], fast_b[mask])
    st_b = mam.ma_state(ma_df[f"ma{MA_FAST}"], ma_df[f"ma{MA_SLOW}"])
    po, kappa = mam.categorical_agreement(tpl["ma_state"][mask], st_b[mask])
    ma_metrics["state_agreement"] = po
    ma_metrics["kappa_state"] = kappa
    ga, da = mam.cross_events(tpl["ma_fast"][mask], tpl["ma_slow"][mask])
    gb, db = mam.cross_events(fast_b[mask], slow_b[mask])
    ma_metrics["golden_jaccard"] = mam.event_jaccard(ga, gb)
    ma_metrics["death_jaccard"] = mam.event_jaccard(da, db)
    ma_score = mam.composite_score(ma_metrics)

    # ================= MA30 相似度指标（复用同一套均线口径） =================
    nz30_b = mam.normalize_ma(ma30_series)
    reb30_b, z30_b, ret30_b = nz30_b["rebase"].values, nz30_b["zscore"].values, nz30_b["return"].values
    ma30_metrics: Dict[str, float] = {}
    ma30_metrics["corr_rebase"] = mam.safe_corr(tpl["ma30_rebase"][mask], reb30_b[mask])
    ma30_metrics["corr_ma_return"] = mam.safe_corr(tpl["ma30_ret"][mask], ret30_b[mask])
    ma30_metrics["dtw_similarity"], _ = mam.dtw_similarity(
        tpl["ma30_z"][mask], z30_b[mask], band)
    ma30_metrics["slope_agreement"] = _slope_agreement(
        tpl["ma30"][mask], ma30_b[mask])
    ma30_score = mam.composite_score(ma30_metrics)

    # ================= 成交量节奏相似度指标（module_volume_rhythm_compare 口径） =================
    st_vol_b = vol_df["state"].values
    vol_metrics: Dict[str, float] = {}
    # 相关系数复用均线模块的带掩码 Pearson（与量能模块内部 np.corrcoef 口径等价）
    vol_metrics["corr_z"] = mam.safe_corr(tpl["vol_z"][mask], vz_b[mask])
    vol_metrics["corr_vr"] = mam.safe_corr(tpl["vol_vr"][mask], vr_b[mask])
    vol_metrics["dtw_similarity"] = vrm.dtw_similarity(
        tpl["vol_z"][mask], vz_b[mask], band)
    vol_metrics["direction_agreement"] = vrm.direction_agreement(
        tpl["vol_z"][mask], vz_b[mask])
    _, vol_kappa = vrm.state_kappa(tpl["vol_state"][mask], st_vol_b[mask])
    vol_metrics["kappa_state"] = vol_kappa
    vol_score = vrm.composite_score(vol_metrics)

    if not (np.isfinite(ma_score) and np.isfinite(ma30_score) and np.isfinite(vol_score)):
        return None

    shape_score = (WEIGHT_MA5 * ma_score
                   + WEIGHT_MA30 * ma30_score
                   + WEIGHT_VOLUME * vol_score)
    # 候选 MA30 角度：取区间首末两个双方均可算的 MA30 点（与 K线图「+测斜率」同口径），
    # 截面 z 标准化与角度相似度由 find_similar_ma5 在全部候选打分完后统一计算
    finite = np.isfinite(tpl["ma30"]) & np.isfinite(ma30_b)
    idxs = np.flatnonzero(finite)
    cand_angle = None
    if idxs.size >= 2:
        i_a, i_b = int(idxs[0]), int(idxs[-1])
        cand_angle = mam.ma_angle_deg(ma30_b[i_a], ma30_b[i_b], i_b - i_a)
    return {
        "shape_score": float(shape_score),
        "ma30_angle": cand_angle,
        "ma5_score": float(ma_score),
        "ma30_score": float(ma30_score),
        "volume_score": float(vol_score),
        "overlap_days": overlap,
        "overlap_ratio": overlap / n_tpl,
    }


# ---------- 全市场扫描主入口 ----------

def find_similar_ma5(template_code: str,
                     start_date: str,
                     end_date: str,
                     top_n: int = DEFAULT_TOP_N,
                     verbose: bool = True) -> List[Dict[str, object]]:
    """扫描全市场，返回与模板在 [start_date, end_date] 综合相似度最高的前 top_n 只。

    综合相似度 = 5日均线相似度×0.4 + 30日均线相似度×0.2 + 成交量走势相似度×0.4，按得分降序。
    返回结果首条固定为模板股票自身（相似度 1.0，不占用 top_n 名额），
    其后为相似度排名前 top_n 的候选股票，共 top_n+1 条。
    每条：ts_code / stock_name / score / ma5_score / ma30_score / volume_score /
          overlap_days / overlap_ratio / is_template
    """
    start, end = _norm_date(start_date), _norm_date(end_date)
    if start > end:
        raise ValueError(f"开始日期 {start} 晚于结束日期 {end}")
    template_code = _resolve_template_code(template_code)

    dates, grouped, name_map = load_market_panel(template_code, start, end)
    if template_code not in grouped:
        raise RuntimeError(f"模板股票 {template_code} 不在 stock_daily_t 中")
    tpl = build_template_features(grouped[template_code], dates)

    results: List[Dict[str, object]] = []
    skipped = 0
    total = len(grouped)
    for idx, (code, g) in enumerate(grouped.items(), 1):
        if verbose and idx % 1000 == 0:
            print(f"  扫描进度 {idx}/{total}，已命中 {len(results)}")
        # 模板股票不参与候选扫描，统一以 1.0 分置顶返回
        if code == template_code:
            continue
        try:
            r = score_candidate(g, dates, tpl)
        except Exception:
            skipped += 1
            continue
        if r is None:
            skipped += 1
            continue
        results.append({
            "ts_code": code,
            "stock_name": name_map.get(code, ""),
            "shape_score": round(r["shape_score"], 4),
            "ma30_angle": r["ma30_angle"],
            "ma5_score": round(r["ma5_score"], 4),
            "ma30_score": round(r["ma30_score"], 4),
            "volume_score": round(r["volume_score"], 4),
            "overlap_days": r["overlap_days"],
            "overlap_ratio": round(r["overlap_ratio"], 3),
            "is_template": False,
        })

    # —— MA30 角度相似度：同批候选（含模板）截面 z 标准化后按 exp(−|Δz|/2) 计算 ——
    tpl_ma30 = tpl["ma30"]
    fin = np.flatnonzero(np.isfinite(tpl_ma30))
    tpl_angle = (mam.ma_angle_deg(tpl_ma30[fin[0]], tpl_ma30[fin[-1]],
                                  int(fin[-1] - fin[0]))
                 if fin.size >= 2 else None)
    angle_map = {r["ts_code"]: r["ma30_angle"] for r in results
                 if r["ma30_angle"] is not None}
    if tpl_angle is not None:
        angle_map[template_code] = tpl_angle
    z_map = mam.angle_z_map(angle_map)
    z_tpl = z_map.get(template_code)
    for r in results:
        r["angle_sim"] = mam.angle_similarity(z_tpl, z_map.get(r["ts_code"]))
        r["score"] = round(W_SHAPE * r["shape_score"] + W_ANGLE * r["angle_sim"], 4)
        r["sim_angle"] = round(r["angle_sim"], 4)

    # —— 结构惩罚：目标与候选最近交易日多空结构不一致时扣分（每条规则 -5%） ——
    penalty_map = msa.structure_penalty_map(
        template_code, [r["ts_code"] for r in results], dates[-1])
    for r in results:
        penalty = penalty_map.get(r["ts_code"], 0.0)
        r["trend_penalty"] = penalty
        if penalty:
            r["score"] = round(r["score"] * (1 - penalty), 4)

    results.sort(key=lambda x: x["score"], reverse=True)
    top = results[:top_n]

    # 模板记录置顶：自身与自身走势完全一致，相似度赋 1.0
    template_row = {
        "ts_code": template_code,
        "stock_name": name_map.get(template_code, ""),
        "score": 1.0,
        "shape_score": 1.0,
        "sim_angle": 1.0,
        "ma30_angle": None,
        "ma5_score": 1.0,
        "ma30_score": 1.0,
        "volume_score": 1.0,
        "overlap_days": len(dates),
        "overlap_ratio": 1.0,
        "is_template": True,
    }
    top = [template_row] + top

    if verbose:
        print("=" * 78)
        print(f"模板 {template_code}（{name_map.get(template_code, '')}）"
              f" {dates[0]}~{dates[-1]}，打分日历 {len(dates)} 个交易日")
        print(f"评分公式：综合相似度 = {W_SHAPE}×(原形态综合分) + {W_ANGLE}×MA30角度相似度；"
              f"原形态综合分 = {WEIGHT_MA5}×5日均线 + {WEIGHT_MA30}×30日均线 "
              f"+ {WEIGHT_VOLUME}×成交量走势；角度相似度 = exp(−|Δz|/2)")
        print(f"扫描 {total} 只 → 参与排名 {len(results)} 只，"
              f"样本不足/异常跳过 {skipped} 只，返回模板 + Top {top_n} 候选"
              f"（共 {len(top)} 只）")
        print("=" * 78)
    return top


# ---------- 主入口 ----------

def main() -> None:
    parser = argparse.ArgumentParser(
        description="5日均线+成交量节奏相似度选股（模板区间 vs 全市场）")
    parser.add_argument("template", type=str,
                        help="模板股票代码，如 688213.SH")
    parser.add_argument("--start", required=True,
                        help="开始日期 YYYYMMDD（含）")
    parser.add_argument("--end", required=True,
                        help="结束日期 YYYYMMDD（含）")
    parser.add_argument("--top", type=int, default=DEFAULT_TOP_N,
                        help=f"相似度排名前N只，默认 {DEFAULT_TOP_N}")
    args = parser.parse_args()

    if args.top <= 0:
        print("❌ --top 必须大于 0")
        sys.exit(1)

    try:
        template_code = _resolve_template_code(args.template)
    except (ValueError, RuntimeError) as exc:
        print(f"❌ 模板股票解析失败：{exc}", file=sys.stderr)
        sys.exit(1)

    print("=" * 80)
    print("🔍 5日均线+成交量节奏相似度选股（模板股票 vs 全市场）")
    print("=" * 80)
    print(f"  目标股票: {template_code}")
    print(f"  日期区间: {args.start} ~ {args.end}")
    print(f"  评分公式: 综合相似度 = {W_SHAPE}×(原形态综合分) + {W_ANGLE}×MA30角度相似度")
    print(f"            原形态综合分 = {WEIGHT_MA5}×5日均线 + {WEIGHT_MA30}×30日均线 "
          f"+ {WEIGHT_VOLUME}×成交量走势；角度相似度 = exp(−|Δz|/2)")
    print(f"  输出: 模板（相似度1.0）置顶 + 相似度倒序排名前 {args.top} 只候选")
    print("=" * 80)

    try:
        top_stocks = find_similar_ma5(
            template_code, args.start, args.end, top_n=args.top)
    except Exception as exc:
        print(f"❌ 计算失败：{exc}", file=sys.stderr)
        sys.exit(1)

    if not top_stocks:
        print("\n⚠️ 没有可比较的股票（模板数据缺失或全市场共同交易日不足）")
        sys.exit(1)

    end_date = _norm_date(args.end)

    # 选股结果入库（便于回测）：模版股票名称取置顶的模板行
    template_name = next((s["stock_name"] for s in top_stocks
                          if s.get("is_template")), "")
    record_selected_stocks(STRATEGY_NAME,
                           [{"ts_code": s["ts_code"], "selected": 1,
                             "similarity": s["score"],
                             "template_stock_name": template_name}
                            for s in top_stocks], end_date)

    print("\n" + "=" * 80)
    print("🎉 5日均线相似选股完成！")
    print("=" * 80)

    print(f"\n🔥 模板置顶 + 相似度排名前{args.top}候选（降序）：")
    for i, s in enumerate(top_stocks, 1):
        tag = " [模板]" if s.get("is_template") else ""
        ang = s.get("ma30_angle")
        ang_txt = "—" if ang is None else f"{ang:+.1f}°"
        print(f"{i:>2}. {s['ts_code']:<11} {s['stock_name']:<9} "
              f"相似度={s['score']:.4f} (原分={s.get('shape_score', 1.0):.3f} "
              f"MA30角={ang_txt} 角相似={s.get('sim_angle', 1.0):.3f} "
              f"MA5={s['ma5_score']:.3f} MA30={s['ma30_score']:.3f} "
              f"量能={s['volume_score']:.3f}) "
              f"共同={s['overlap_days']}天{tag}")


if __name__ == "__main__":
    main()

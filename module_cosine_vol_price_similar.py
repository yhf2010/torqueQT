#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
基于 stock_vol_price_feature_t 的余弦相似度量价走势检索。

三个入口参数
    -t/--target  目标股票：688213.SH / 688213 / 思特威 / 思特威-W
    -s/--start   开始日期：2026-10-08 或 20261008
    -e/--end     截止日期：2026-12-11 或 20261211
缺省时进入交互输入；其余参数见 -h。

方法
----
表内只有两列布尔特征，组合成每日 4 状态量价耦合标签
    state = is_volume_surge * 2 + is_up
        0 缩量下跌   1 缩量上涨   2 放量下跌   3 放量上涨

三个余弦分别落在表内两列特征的不同编码上，再加权合成一个总余弦：

    1) 状态一致率  cos <onehot(state_1..state_T), onehot(...) >
       长度 4T 的独热向量，每日恰有一个 1，故余弦 = 同状态日数 / 共同交易日数
    2) cos_surge = cos <1[放量]_t, 1[放量]_t'>   放量日重合度（按放量天数归一）
    3) cos_up    = cos <1[上涨]_t, 1[上涨]_t'>   上涨日重合度（按上涨天数归一）

    S = w1·状态一致率 + w2·cos_surge + w3·cos_up     默认 0.50 / 0.25 / 0.25

最终相似度（本模块输出、排序与阈值都按它）：
    S_final = 0.6 · S + 0.4 · MA30角度相似度
    MA30 角度 θ = atan((MA30_end/MA30_start − 1) × 100 ÷ 交易日数)（与 K 线图「+测斜率」同口径，
    取目标区间两端点的 stock_daily_t.ma30），角度相似度 = exp(−|Δz| / 2)，其中 z 为该批
    样本内 MA30 角度的截面标准分（消除牛熊整体斜率平移）；角度不可算时取中性 0.5

为什么要三项相加而不止一项：47 日窗口下状态一致率只有 1/47≈0.021 的分辨率，
前 100 名只落在 7 个档位上（实测第 2~6 名全部并列 37/47），单靠它无法排序；
两个按天数归一化的余弦是连续的，既拆同分，也额外刻画"强度是否匹配"。

结构余弦（四状态占比的余弦）实测在本窗口无区分力——全市场均 0.977、标准差 0.021，
与主信号秩相关仅 0.03，故只作诊断列输出，不参与打分。
"""

import os
import sys
import argparse
import warnings
import unicodedata
from datetime import datetime

import numpy as np
import pandas as pd
import pymysql

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from module_ma5_similarity_compare import angle_similarity, angle_z_map, ma30_angle_map

warnings.filterwarnings("ignore")

STATE_NAME = ("缩量下跌", "缩量上涨", "放量下跌", "放量上涨")   # state = surge*2 + up

# ---------------------------------------------------------------- 数据库配置
DB_CONFIG = {
    "host": os.getenv("STOCK_DB_HOST", "localhost"),
    "port": int(os.getenv("STOCK_DB_PORT", "3306")),
    "user": os.getenv("STOCK_DB_USER", "root"),
    "password": os.getenv("STOCK_DB_PASSWORD", "12345678"),
    "database": os.getenv("STOCK_DB_NAME", "stock_daily_db"),
    "charset": "utf8mb4",
}

DEFAULT_W = {"state": 0.50, "surge": 0.25, "up": 0.25}
DEFAULT_MIN_OVERLAP_R = 0.6  # 最少共同交易日占窗口比例

# 最终相似度合成权重：原余弦 60% + MA30 角度相似度 40%
W_BASE, W_ANGLE = 0.60, 0.40


# ================================================================ 基础工具
def get_conn(dict_cursor=True):
    """
    建立 MySQL 连接。
    dict_cursor=True  -> dict 行，供名称解析
    dict_cursor=False -> 元组行，pandas.read_sql 必须用这种，否则表头会混进数据
    """
    kw = {"cursorclass": pymysql.cursors.DictCursor} if dict_cursor else {}
    return pymysql.connect(**DB_CONFIG, **kw)


def norm_date(s):
    """20261008 / 2026-10-08 / 2026/10/08 -> YYYYMMDD"""
    if s is None:
        return None
    s = str(s).strip().replace("-", "").replace("/", "").replace(".", "")
    if len(s) != 8 or not s.isdigit():
        raise ValueError("日期格式无法识别: %r（示例：2026-10-08 或 20261008）" % s)
    datetime.strptime(s, "%Y%m%d")
    return s


def fmt_date(d):
    return "%s-%s-%s" % (d[:4], d[4:6], d[6:])


def disp_width(s):
    w = 0
    for ch in str(s):
        w += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return w


def pad(s, width, align="left"):
    s = str(s)
    gap = max(0, width - disp_width(s))
    return (" " * gap + s) if align == "right" else (s + " " * gap)


# ================================================================ 标的解析
def infer_suffix(code):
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
        hint = "；量价特征表当前只有 .SH / .SZ 标的，北交所暂无数据" if suf == "BJ" else ""
        raise ValueError("库中找不到代码 %s（stock_info_t 无此记录）%s" % (ts_code, hint))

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


def fetch_df(cur, sql, params=None):
    """用 DictCursor 手工组 DataFrame。pymysql 的 DictCursor 不能直接交给 pandas.read_sql，
    否则列名会被当成一行数据混进来。"""
    cur.execute(sql, params or ())
    rows = cur.fetchall()
    return pd.DataFrame(rows) if rows else pd.DataFrame()


def load_names(conn):
    cur = conn.cursor()
    df = fetch_df(cur, "SELECT ts_code, stock_name, industry FROM stock_info_t")
    df["stock_name"] = df["stock_name"].str.replace(" ", "", regex=False)
    return df.set_index("ts_code")


# ================================================================ 取数与矩阵化
def load_features(start, end, conn):
    """
    只读 stock_vol_price_feature_t。该表是唯一的特征来源。
    """
    sql = """
        SELECT ts_code, trade_date, is_volume_surge, is_up
        FROM stock_vol_price_feature_t
        WHERE trade_date BETWEEN %s AND %s
    """
    df = fetch_df(conn.cursor(), sql, (start, end))
    if df.empty:
        raise ValueError("量价特征表在 %s ~ %s 无任何数据" % (fmt_date(start), fmt_date(end)))
    df["trade_date"] = df["trade_date"].astype(str)
    df["state"] = df["is_volume_surge"].astype(np.int8) * 2 + df["is_up"].astype(np.int8)
    return df


def build_matrices(df):
    """长表 -> (codes, dates, state 矩阵, 出现掩码矩阵)"""
    st = df.pivot(index="ts_code", columns="trade_date", values="state")
    dates = sorted(df["trade_date"].unique())
    st = st.reindex(columns=dates)
    codes = st.index.to_numpy()
    mask = (~st.isna()).to_numpy().astype(np.float32)
    S = np.nan_to_num(st.to_numpy(), nan=0).astype(np.int8)
    return codes, dates, S, mask


# ================================================================ 余弦核心
def cosine_similarity(idx, S, mask, weights, min_overlap):
    """
    以全市场为目标行，一次性算出目标与所有标的的余弦分量（纯矩阵运算，无逐只循环）。
    返回 (n,) / (n,4) 的向量数组。
    """
    n, T = S.shape
    m_t = mask[idx]                                  # (T,)
    o_t = {k: ((S[idx] == k) & (m_t > 0)).astype(np.float32) for k in range(4)}

    common = mask @ m_t                              # 共同交易日数
    agree = np.zeros(n, np.float32)
    counts = np.zeros((n, 4), np.float32)
    for k in range(4):
        Ok = ((S == k) & (mask > 0)).astype(np.float32)
        agree += Ok @ o_t[k]                         # 同状态日数
        counts[:, k] = Ok.sum(1)

    present = mask.sum(1)
    comp = counts / np.maximum(present, 1)[:, None]   # 四状态占比（结构块）
    c_t = comp[idx]
    dot = comp @ c_t
    nrm = np.linalg.norm(comp, axis=1) * np.linalg.norm(c_t)
    cos_comp = np.divide(dot, nrm, out=np.zeros(n, np.float32), where=nrm > 0)

    # 放量 / 上涨 两个二值通道的余弦（诊断用，不参与打分）
    def _binary_cos(flags):
        B = (flags & (mask > 0)).astype(np.float32)
        b_t = B[idx]
        num = B @ b_t                                # 共同命中日
        d1 = B @ m_t                                 # 本股命中日（限共同日）
        d2 = np.full(n, float(b_t @ m_t), np.float32)  # 目标命中日（限共同日）
        out = np.zeros(n, np.float32)
        ok = (d1 > 0) & (d2 > 0)
        out[ok] = num[ok] / np.sqrt(d1[ok] * d2[ok])
        both_zero = (d1 <= 0) & (d2 <= 0)
        out[both_zero] = 1.0                         # 双方窗口内都没出现该事件
        return out

    cos_surge = _binary_cos(S >= 2)                  # 放量 = state 2/3
    cos_up = _binary_cos((S == 1) | (S == 3))        # 上涨 = state 1/3

    expected = dot                                   # 独立假设下的期望一致率 = 结构向量内积
    agree_rate = np.divide(agree, np.maximum(common, 1),
                           out=np.zeros(n, np.float32), where=common > 0)
    lift = np.divide(agree_rate, expected, out=np.zeros(n, np.float32), where=expected > 1e-9)

    # 三通道余弦融合
    S_total = (weights["state"] * agree_rate + weights["surge"] * cos_surge
               + weights["up"] * cos_up)

    valid = (common >= min_overlap) & (present > 0)
    valid[idx] = False

    return pd.DataFrame({
        "ts_code": None,
        "row": np.arange(n),
        "common": common.astype(np.int32),
        "agree": agree.astype(np.int32),
        "agree_rate": agree_rate,
        "cos_comp": cos_comp,
        "cos_surge": cos_surge,
        "cos_up": cos_up,
        "lift": lift,
        "s_total": S_total,
        "expected": expected,
        "valid": valid,
    }), comp, present, agree_rate


# ================================================================ 主流程
def find_similar_cosine(target, start, end, top_n=20, weights=None,
                        min_overlap=None, conn=None):
    own_conn = conn is None
    if own_conn:
        conn = get_conn(dict_cursor=True)
    try:
        ts_code, name, industry = resolve_target(target, conn)
        df = load_features(start, end, conn)
        names = load_names(conn)
    finally:
        if own_conn:
            conn.close()

    codes, dates, S, mask = build_matrices(df)
    if dates[0] > start:
        print("⚠️  量价特征表最早只有 %s 的交易日，早于该日的区间已自动截断" % fmt_date(dates[0]))
    if dates[-1] < end:
        print("⚠️  量价特征表最新只到 %s，晚于该日的区间已自动截断" % fmt_date(dates[-1]))
    if ts_code not in set(codes):
        raise ValueError(
            "目标 %s 在 %s ~ %s 的量价特征表中无记录（可能为北交所标的、停牌或次新股）"
            % (ts_code, fmt_date(dates[0]), fmt_date(dates[-1]))
        )

    idx = int(np.where(codes == ts_code)[0][0])
    T = len(dates)
    if T < 20:
        print("⚠️  窗口仅 %d 个交易日，状态一致率的分辨率为 1/%d，前段排名会出现同分并列；"
              "建议窗口 ≥ 40 个交易日" % (T, T))
    if min_overlap is None:
        min_overlap = max(10, int(round(DEFAULT_MIN_OVERLAP_R * T)))
    min_overlap = min(min_overlap, T)

    w = dict(DEFAULT_W)
    if weights:
        w.update({k: v for k, v in weights.items() if v is not None})
    tot = sum(w.values()) or 1.0
    w = {k: v / tot for k, v in w.items()}

    sim, comp, present, agree_rate = cosine_similarity(idx, S, mask, w, min_overlap)

    sim["ts_code"] = codes[sim["row"].to_numpy()]
    sim = sim[sim["valid"]].drop(columns=["valid", "row"]).copy()
    sim = sim.join(names, on="ts_code")
    sim["stock_name"] = sim["stock_name"].fillna("-")
    sim["industry"] = sim["industry"].fillna("-")
    sim["verdict"] = np.where(sim["lift"] >= 1.80, "高度同步",
                       np.where(sim["lift"] >= 1.45, "中度同步",
                         np.where(sim["lift"] >= 1.15, "弱同步", "不同步")))

    # 状态一致率是离散的（1/T 分辨率），短窗口会大量同分，用连续的结构余弦兜底排序
    if sim.empty:
        raise ValueError("没有标的满足「共同交易日 ≥ %d 天」，请缩短日期范围或降低 --min-days" % min_overlap)
    # MA30 夹角相似度：最终相似度 = 原余弦 × 60% + 角度相似度 × 40%
    angle_map = ma30_angle_map([ts_code] + sim["ts_code"].tolist(), dates[0], dates[-1])
    z_map = angle_z_map(angle_map)          # 同批样本截面标准化，消除牛熊整体斜率平移
    tgt_angle = angle_map.get(ts_code)
    z_tpl = z_map.get(ts_code)
    sim["s_cosine"] = sim["s_total"]
    sim["ma30_angle"] = sim["ts_code"].map(angle_map).astype(float)
    sim["angle_z"] = sim["ts_code"].map(z_map)
    sim["angle_sim"] = [angle_similarity(z_tpl, z) for z in sim["angle_z"]]
    sim["s_total"] = W_BASE * sim["s_cosine"] + W_ANGLE * sim["angle_sim"]

    base = float(sim["s_total"].mean())
    sim["multiple"] = sim["s_total"] / base if base > 0 else 0.0
    sim = sim.sort_values(["s_total", "cos_comp", "agree"], ascending=False).reset_index(drop=True)
    sim["rank"] = np.arange(1, len(sim) + 1)

    tgt = {
        "ts_code": ts_code, "name": name, "industry": industry or "-",
        "n_dates": T, "start": dates[0], "end": dates[-1], "min_overlap": min_overlap,
        "n_universe": int(len(sim)),
        "weights": w,
        "present": int(present[idx]),
        "agree_self": float(agree_rate[idx]),
        "comp": comp[idx].tolist(),
        "surge_days": int(((S[idx] >= 2) & (mask[idx] > 0)).sum()),
        "up_days": int((((S[idx] == 1) | (S[idx] == 3)) & (mask[idx] > 0)).sum()),
        "market_base": float(np.mean(sim["expected"])),
        "s_mean": float(sim["s_total"].mean()),
        "s_p95": float(sim["s_total"].quantile(0.95)),
        "ma30_angle": tgt_angle,
    }
    return sim.head(top_n), tgt


# ================================================================ 报表
def print_report(sim, ctx, top_n):
    line = "=" * 122
    print("\n" + line)
    print("目标标的 : %s  (%s)   行业: %s" % (ctx["name"], ctx["ts_code"], ctx["industry"]))
    print("计算区间 : %s ~ %s  （%d 个交易日，目标实际有数据 %d 天）"
          % (fmt_date(ctx["start"]), fmt_date(ctx["end"]), ctx["n_dates"], ctx["present"]))
    print("样本空间 : %d 只（共同交易日 ≥ %d 天）" % (ctx["n_universe"], ctx["min_overlap"]))
    w = ctx["weights"]
    print("余弦融合 : S = %.2f×状态一致率 + %.2f×放量余弦 + %.2f×上涨余弦"
          % (w["state"], w["surge"], w["up"]))
    print(line)

    c = ctx["comp"]
    print("目标量价画像：放量 %d 天（%.0f%%）  上涨 %d 天（%.0f%%）"
          % (ctx["surge_days"], 100.0 * ctx["surge_days"] / max(ctx["n_dates"], 1),
             ctx["up_days"], 100.0 * ctx["up_days"] / max(ctx["n_dates"], 1)))
    print("              四状态占比  " + " | ".join(
        "%s %.0f%%" % (n, c[k] * 100) for k, n in enumerate(STATE_NAME)))
    print("随机基线   : 独立假设下平均状态一致率 %.3f；全市场 S 均值 %.3f（95 分位 %.3f）"
          % (ctx["market_base"], ctx["s_mean"], ctx["s_p95"]))
    print(line)

    cols = [("排名", 4, "right"), ("代码", 10, "left"), ("名称", 10, "left"), ("行业", 13, "left"),
            ("相似度", 7, "right"), ("MA30角", 7, "right"), ("角度相似", 8, "right"),
            ("倍率", 6, "right"), ("状态一致", 8, "right"),
            ("放量", 6, "right"), ("上涨", 6, "right"), ("同步倍数", 8, "right"),
            ("共同日", 7, "right"), ("判定", 9, "left")]
    print("".join(pad(t, w, a) + " " for t, w, a in cols))
    print("-" * 122)
    for _, r in sim.iterrows():
        ang = r["ma30_angle"]
        vals = [int(r["rank"]), r["ts_code"], r["stock_name"][:9], r["industry"][:12],
                "%.4f" % r["s_total"],
                "—" if pd.isna(ang) else "%.1f°" % ang,
                "%.3f" % r["angle_sim"],
                "%.2f×" % r["multiple"], "%.3f" % r["agree_rate"],
                "%.3f" % r["cos_surge"], "%.3f" % r["cos_up"], "%.2f×" % r["lift"],
                "%d/%d" % (int(r["common"]), ctx["n_dates"]), r["verdict"]]
        print("".join(pad(v, w, a) + " " for v, (_, w, a) in zip(vals, cols)))
    print("-" * 122)
    print("相似度    = 原余弦·%.2f + MA30角度相似·%.2f（原余弦见 CSV「原余弦」列）"
          % (W_BASE, W_ANGLE))
    print("MA30角    = 区间两端 MA30 连线与横轴夹角 atan(日均涨跌幅%%)，目标区间角度 %s"
          % ("—" if ctx.get("ma30_angle") is None else "%.2f°" % ctx["ma30_angle"]))
    print("角度相似  = exp(−|目标z − 候选z| / 2)，z 为同批样本内 MA30 角度的截面标准分；"
          "角度缺失取 0.5")
    print("余弦S     = 状态一致率·%.2f + 放量余弦·%.2f + 上涨余弦·%.2f，取值 0~1"
          % (w["state"], w["surge"], w["up"]))
    print("状态一致  = 同状态日数 / 共同交易日数（4T 维独热向量的余弦）；结构 = 四状态占比余弦（仅诊断）")
    print("放量/上涨 = 同日二值序列余弦，按各自天数归一；倍率 = S / 全市场均值")
    print("同步倍数  = 状态一致率 / 独立假设期望一致率，判定档位 1.15 / 1.45 / 1.80")
    print(line)


def main():
    ap = argparse.ArgumentParser(
        description="用余弦相似度检索量价走势相近的股票（数据源：stock_vol_price_feature_t）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  python cosine_vol_price.py -t 思特威 -s 2026-10-08 -e 2026-12-11 -n 20
  python cosine_vol_price.py -t 688213.SH -s 20261008 -e 20261211 -n 30
  python cosine_vol_price.py -t 思特威 -s 2026-10-08 -e 2026-12-11 --w-surge 0.4 --w-state 0.4
""")
    ap.add_argument("-t", "--target", help="目标股票：688213.SH / 688213 / 思特威")
    ap.add_argument("-s", "--start", help="开始日期：2026-10-08 或 20261008")
    ap.add_argument("-e", "--end", help="截止日期：2026-12-11 或 20261211")
    ap.add_argument("-n", "--top", type=int, default=20, help="输出前 N 名，默认 20；0 表示全部")
    ap.add_argument("-o", "--output", help="CSV 输出路径，默认自动命名")
    ap.add_argument("--no-csv", action="store_true", help="不写 CSV")
    ap.add_argument("--w-state", type=float, default=None, help="状态一致率权重，默认 0.50")
    ap.add_argument("--w-surge", type=float, default=None, help="放量余弦权重，默认 0.25")
    ap.add_argument("--w-up", type=float, default=None, help="上涨余弦权重，默认 0.25")
    ap.add_argument("--min-days", type=int, default=None,
                    help="最少共同交易日，默认取窗口 60%%（≥10）")
    args = ap.parse_args()

    target = args.target or input("目标股票（代码或名称）：").strip()
    start = args.start or input("开始日期（YYYY-MM-DD）：").strip()
    end = args.end or input("截止日期（YYYY-MM-DD）：").strip()
    start, end = norm_date(start), norm_date(end)
    if start > end:
        raise SystemExit("开始日期不能晚于截止日期")

    top_n = args.top if args.top and args.top > 0 else 10 ** 9
    try:
        sim, ctx = find_similar_cosine(target, start, end, top_n=top_n,
                                       weights={"state": args.w_state, "surge": args.w_surge,
                                                "up": args.w_up},
                                       min_overlap=args.min_days)
    except ValueError as e:
        raise SystemExit("错误：%s" % e)
    print_report(sim, ctx, top_n)

    if not args.no_csv:
        path = args.output or "cosine_%s_%s_%s.csv" % (ctx["ts_code"].replace(".", "_"), start, end)
        out = sim.rename(columns={
            "rank": "排名", "ts_code": "代码", "stock_name": "名称", "industry": "行业",
            "s_total": "相似度", "s_cosine": "原余弦", "ma30_angle": "MA30角度",
            "angle_sim": "角度相似度", "multiple": "倍率", "agree_rate": "状态一致率",
            "cos_surge": "放量余弦", "cos_up": "上涨余弦", "cos_comp": "结构余弦",
            "lift": "同步倍数", "common": "共同交易日", "agree": "同状态日数",
            "verdict": "判定", "expected": "随机期望一致率",
        })
        out = out[["排名", "代码", "名称", "行业", "相似度", "原余弦", "MA30角度", "角度相似度",
                   "倍率", "状态一致率", "放量余弦", "上涨余弦", "结构余弦", "同步倍数",
                   "共同交易日", "同状态日数", "判定", "随机期望一致率"]]
        out.insert(0, "目标", "%s %s" % (ctx["ts_code"], ctx["name"]))
        out.insert(1, "区间", "%s~%s" % (fmt_date(start), fmt_date(end)))
        out.to_csv(path, index=False, encoding="utf-8-sig")
        print("已输出 CSV：%s（%d 行）" % (path, len(out)))
    return sim, ctx


if __name__ == "__main__":
    main()

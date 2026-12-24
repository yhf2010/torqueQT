#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
基于 stock_daily_t 计算布林轨（BOLL）并写入 boll_daily_t。

口径说明
--------
    close_qfq = close * qfq_adj_factor / qfq_adj_factor(该股最新一期)
    MID       = MA20(close_qfq)
    SD        = 20 日滚动标准差
    UP        = MID + 2*SD
    LOW       = MID - 2*SD
    width_pct = (UP - LOW) / MID * 100
    pctb      = (close_qfq - LOW) / (UP - LOW) * 100

    标准差默认用「总体标准差」(ddof=0)，与 stock_daily_factor_t 中的
    boll_upper/mid/lower（tushare stk_factor 口径）逐日对齐，实测误差 0.0002。
    若需与通达信/同花顺画线对齐，加 --samp 改用样本标准差 (ddof=1)，
    带宽约宽 2.6%（sqrt(20/19)）。

    注意：stock_daily_t.qfq_adj_factor 命名有误导，它实际是「累计后复权因子」
          （close_hfq = close * adj_factor），前复权需除以最新因子。

断档过滤（gap filter）
----------------------
    A股停牌会造成 K 线序列断裂，固定 20 根窗口可能横跨数月而失真。
    以下任一条件不满足时，该日 BOLL 不输出（不写库）：
      1) 窗口内可用 K 线数 == 20（不足 20 根，如新股上市初期）；
      2) 窗口内缺失交易日数 <= --max-missing（默认 3）；
      3) 窗口首尾自然日跨度 <= --max-span（默认 40 天）。

增量更新
--------
    默认只计算最新交易日（或指定日期/区间），只回看 60 个交易日用于取窗口。
    因前复权序列锚定「最新复权因子」，若某股发生除权除息（最新因子变化），
    历史 BOLL 会整体失真。脚本会自动识别 adj_last 变化的股票并全量重算其历史，
    其余股票仅增量计算。boll_daily_t 每行都记录 adj_last 便于比对。

用法:
    python update_stock_daily_boll.py                      # 增量：最新交易日
    python update_stock_daily_boll.py 20261127             # 增量：指定交易日
    python update_stock_daily_boll.py 20261101 20261127    # 增量：日期区间
    python update_stock_daily_boll.py full                 # 全量重建（首次初始化用）
    python update_stock_daily_boll.py full --samp          # 全量重建（通达信口径）
    python update_stock_daily_boll.py --max-missing 1 --max-span 30
"""

import os
import sys
import time
from datetime import datetime

import numpy as np
import pandas as pd

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from module_mysql_connection import get_mysql_connection, close_connection

# ---------------------------------------------------------------- 参数常量
WINDOW = 20                 # 布林周期
K_SIGMA = 2.0               # 标准差倍数
NEED_BARS = 60              # 增量模式回看的交易日数（20 根窗口 + 停牌/缺口缓冲）
BATCH_STOCKS = 800          # 每批处理的股票数（控制内存与单次写入量）
CHUNK_INSERT = 5000         # 单次 executemany 的行数

DEFAULT_MAX_MISSING = 3     # 窗口内允许缺失的交易日数
DEFAULT_MAX_SPAN = 40       # 窗口首尾允许的自然日跨度

TABLE = "boll_daily_t"


# ---------------------------------------------------------------- 建表
def ensure_table(conn):
    """创建 boll_daily_t（如不存在）。主键 (ts_code, trade_date)。"""
    ddl = f"""
        CREATE TABLE IF NOT EXISTS {TABLE} (
            ts_code     VARCHAR(20) NOT NULL COMMENT '股票代码',
            trade_date  VARCHAR(8)  NOT NULL COMMENT '交易日期',
            close_qfq   DOUBLE      DEFAULT NULL COMMENT '前复权收盘价(计算输入)',
            boll_mid    DOUBLE      DEFAULT NULL COMMENT 'BOLL中轨=MA20',
            boll_up     DOUBLE      DEFAULT NULL COMMENT 'BOLL上轨=MID+2SD',
            boll_low    DOUBLE      DEFAULT NULL COMMENT 'BOLL下轨=MID-2SD',
            width_pct   DOUBLE      DEFAULT NULL COMMENT '带宽%=(UP-LOW)/MID*100',
            pctb        DOUBLE      DEFAULT NULL COMMENT '%B=(C-LOW)/(UP-LOW)*100',
            win_start   VARCHAR(8)  DEFAULT NULL COMMENT '窗口首日',
            win_bars    INT         DEFAULT NULL COMMENT '窗口内K线数',
            miss_days   INT         DEFAULT NULL COMMENT '窗口内缺失交易日数',
            span_days   INT         DEFAULT NULL COMMENT '窗口首尾自然日跨度',
            adj_last    DOUBLE      DEFAULT NULL COMMENT '所用最新复权因子',
            calc_time   TIMESTAMP   NOT NULL DEFAULT CURRENT_TIMESTAMP
                                    ON UPDATE CURRENT_TIMESTAMP COMMENT '计算时间',
            PRIMARY KEY (ts_code, trade_date),
            KEY idx_date (trade_date)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='股票布林轨日线(基于stock_daily_t自算)'
    """
    with conn.cursor() as cursor:
        cursor.execute(ddl)
    conn.commit()


# ---------------------------------------------------------------- 读取工具
def get_latest_trade_date(conn):
    """数据库中最新交易日"""
    with conn.cursor() as cursor:
        cursor.execute("SELECT MAX(trade_date) AS d FROM stock_daily_t")
        row = cursor.fetchone()
    return row['d'] if row else None


def get_market_calendar(conn, start_date=None, end_date=None):
    """全市场交易日历（升序），用于计算窗口内缺失交易日数。"""
    sql = "SELECT DISTINCT trade_date FROM stock_daily_t WHERE 1=1"
    params = []
    if start_date:
        sql += " AND trade_date >= %s"
        params.append(start_date)
    if end_date:
        sql += " AND trade_date <= %s"
        params.append(end_date)
    sql += " ORDER BY trade_date"
    with conn.cursor() as cursor:
        cursor.execute(sql, params)
        return [r['trade_date'] for r in cursor.fetchall()]


def get_fetch_start_date(conn, start_date, need_bars=NEED_BARS):
    """按交易日回看 need_bars 根，返回该股窗口取数的起始日期。

    严格按库内交易日回看，避免长假导致自然日窗口内交易日不足。
    """
    sql = """
        SELECT DISTINCT trade_date FROM stock_daily_t
        WHERE trade_date <= %s ORDER BY trade_date DESC LIMIT %s
    """
    with conn.cursor() as cursor:
        cursor.execute(sql, (start_date, need_bars))
        dates = [r['trade_date'] for r in cursor.fetchall()]
    return min(dates) if dates else None


def load_adj_last(conn):
    """每只股票最新一期复权因子（用于前复权锚定）。"""
    sql = """
        SELECT ts_code, qfq_adj_factor FROM (
            SELECT ts_code, qfq_adj_factor,
                   ROW_NUMBER() OVER (PARTITION BY ts_code ORDER BY trade_date DESC) rn
            FROM stock_daily_t WHERE qfq_adj_factor IS NOT NULL
        ) t WHERE rn = 1
    """
    with conn.cursor() as cursor:
        cursor.execute(sql)
        rows = cursor.fetchall()
    return {r['ts_code']: float(r['qfq_adj_factor']) for r in rows}


def load_stored_adj(conn):
    """boll_daily_t 中每只股票最近一行记录的 adj_last（用于识别是否需重算）。"""
    sql = """
        SELECT ts_code, adj_last FROM (
            SELECT ts_code, adj_last,
                   ROW_NUMBER() OVER (PARTITION BY ts_code ORDER BY trade_date DESC) rn
            FROM boll_daily_t WHERE adj_last IS NOT NULL
        ) t WHERE rn = 1
    """
    try:
        with conn.cursor() as cursor:
            cursor.execute(sql)
            rows = cursor.fetchall()
        return {r['ts_code']: float(r['adj_last']) for r in rows}
    except Exception:
        return {}


def load_daily(conn, codes, fetch_start=None, end_date=None):
    """读取指定股票集合的日线（只取计算所需字段）。"""
    if not codes:
        return pd.DataFrame()
    placeholders = ", ".join(["%s"] * len(codes))
    sql = f"""
        SELECT ts_code, trade_date, `close`, qfq_adj_factor
        FROM stock_daily_t
        WHERE ts_code IN ({placeholders})
    """
    params = list(codes)
    if fetch_start:
        sql += " AND trade_date >= %s"
        params.append(fetch_start)
    if end_date:
        sql += " AND trade_date <= %s"
        params.append(end_date)
    with conn.cursor() as cursor:
        cursor.execute(sql, params)
        rows = cursor.fetchall()
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows)
    df['close'] = pd.to_numeric(df['close'], errors='coerce')
    df['qfq_adj_factor'] = pd.to_numeric(df['qfq_adj_factor'], errors='coerce')
    return df


# ---------------------------------------------------------------- 核心计算
def compute_boll(df, adj_last_map, cal_ord, ddof=0,
                 max_missing=DEFAULT_MAX_MISSING, max_span=DEFAULT_MAX_SPAN):
    """
    计算布林轨，并返回 (有效行 DataFrame, 统计字典)。

    :param df: 含 ts_code/trade_date/close/qfq_adj_factor 的日线
    :param adj_last_map: {ts_code: 最新复权因子}
    :param cal_ord: {trade_date: 交易日序号}，用于统计窗口内缺失交易日
    :param ddof: 0=总体标准差(tushare口径) 1=样本标准差(通达信口径)
    """
    stat = {"input": len(df), "no_factor": 0, "no_adj_last": 0,
            "short_window": 0, "gap_reject": 0, "zero_sd": 0, "valid": 0}

    if df.empty:
        return pd.DataFrame(), stat

    df = df.copy()
    df['adj_last'] = df['ts_code'].map(adj_last_map)

    # 无最新因子 / 无当日因子 / 收盘价异常 -> 不可用（会在断档统计中体现）
    stat['no_adj_last'] = int(df['adj_last'].isna().sum())
    bad_factor = df['qfq_adj_factor'].isna() | (df['qfq_adj_factor'] <= 0)
    stat['no_factor'] = int(bad_factor.sum())
    df = df[~bad_factor & df['adj_last'].notna() & (df['close'] > 0)]
    if df.empty:
        return pd.DataFrame(), stat

    # 前复权：原始价 × 当日累计复权因子 ÷ 最新累计复权因子（锚定最新价）
    df['close_qfq'] = df['close'] * df['qfq_adj_factor'] / df['adj_last']
    df = df.sort_values(['ts_code', 'trade_date']).reset_index(drop=True)

    g = df.groupby('ts_code', sort=False)
    df['boll_mid'] = g['close_qfq'].transform(
        lambda s: s.rolling(WINDOW, min_periods=WINDOW).mean())
    df['sd'] = g['close_qfq'].transform(
        lambda s: s.rolling(WINDOW, min_periods=WINDOW).std(ddof=ddof))

    # 窗口首日与缺口度量
    df['win_start'] = g['trade_date'].shift(WINDOW - 1)
    df['win_bars'] = df['close_qfq'].notna().astype(int)
    df['win_bars'] = df.groupby('ts_code', sort=False)['win_bars'].transform(
        lambda s: s.rolling(WINDOW, min_periods=1).sum())

    idx_first = df['win_start'].map(cal_ord)
    idx_last = df['trade_date'].map(cal_ord)
    df['miss_days'] = (idx_last - idx_first + 1 - WINDOW).clip(lower=0)
    df['span_days'] = (
        pd.to_datetime(df['trade_date'], format='%Y%m%d')
        - pd.to_datetime(df['win_start'], format='%Y%m%d')
    ).dt.days

    stat['short_window'] = int((df['boll_mid'].isna()).sum())
    gap_bad = (df['miss_days'] > max_missing) | (df['span_days'] > max_span)
    gap_bad = gap_bad.fillna(False) & df['boll_mid'].notna()
    stat['gap_reject'] = int(gap_bad.sum())

    # 计算上下轨与派生指标
    df['boll_up'] = df['boll_mid'] + K_SIGMA * df['sd']
    df['boll_low'] = df['boll_mid'] - K_SIGMA * df['sd']
    rng = df['boll_up'] - df['boll_low']
    zero_sd = rng <= 1e-12
    stat['zero_sd'] = int((zero_sd & df['boll_mid'].notna()).sum())
    df['width_pct'] = np.where(zero_sd, np.nan, rng / df['boll_mid'] * 100)
    df['pctb'] = np.where(zero_sd, np.nan,
                          (df['close_qfq'] - df['boll_low']) / rng * 100)

    out = df[df['boll_mid'].notna() & ~gap_bad].copy()
    stat['valid'] = len(out)
    return out, stat


# ---------------------------------------------------------------- 写库
def upsert_boll(conn, out, start_date=None, end_date=None):
    """按 (ts_code, trade_date) 幂等写入；返回写入行数。"""
    if out is None or out.empty:
        return 0

    if start_date:
        out = out[out['trade_date'] >= start_date]
    if end_date:
        out = out[out['trade_date'] <= end_date]
    if out.empty:
        return 0

    cols = ["ts_code", "trade_date", "close_qfq", "boll_mid", "boll_up", "boll_low",
            "width_pct", "pctb", "win_start", "win_bars", "miss_days", "span_days",
            "adj_last"]
    upd = ", ".join([f"{c}=VALUES({c})" for c in cols[2:]])
    sql = (f"INSERT INTO {TABLE} ({', '.join(cols)}) "
           f"VALUES ({', '.join(['%s'] * len(cols))}) "
           f"ON DUPLICATE KEY UPDATE {upd}")

    out = out.astype(object).where(pd.notnull(out), None)
    data = [tuple(r) for r in out[cols].itertuples(index=False, name=None)]

    written = 0
    with conn.cursor() as cursor:
        for i in range(0, len(data), CHUNK_INSERT):
            cursor.executemany(sql, data[i:i + CHUNK_INSERT])
            conn.commit()
            written += len(data[i:i + CHUNK_INSERT])
    return written


def delete_range(conn, codes, start_date, end_date):
    """重算前清除指定股票在区间内的旧记录（避免断档后残留脏数据）。"""
    if not codes:
        return 0
    placeholders = ", ".join(["%s"] * len(codes))
    sql = (f"DELETE FROM {TABLE} WHERE ts_code IN ({placeholders}) "
           f"AND trade_date BETWEEN %s AND %s")
    with conn.cursor() as cursor:
        n = cursor.execute(sql, list(codes) + [start_date, end_date])
    conn.commit()
    return n or 0


# ---------------------------------------------------------------- 主流程
def parse_args(argv):
    """解析命令行：位置参数支持 日期区间 / full；--flag 形式为可选参数。"""
    opts = {
        "mode": "incremental",
        "start": None, "end": None,
        "ddof": 0,
        "max_missing": DEFAULT_MAX_MISSING,
        "max_span": DEFAULT_MAX_SPAN,
    }
    positional = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "full":
            opts["mode"] = "full"
        elif a == "--samp":
            opts["ddof"] = 1
        elif a == "--pop":
            opts["ddof"] = 0
        elif a in ("--max-missing", "--max-span") and i + 1 < len(argv):
            key = a.replace("--", "").replace("-", "_")
            opts[key] = int(argv[i + 1])
            i += 1
        elif a.startswith("-"):
            print(f"⚠️ 忽略未知参数: {a}")
        else:
            positional.append(a)
        i += 1

    if opts["mode"] != "full":
        if len(positional) >= 2:
            opts["start"], opts["end"] = positional[0], positional[1]
        elif len(positional) == 1:
            opts["start"] = opts["end"] = positional[0]
    return opts


def main():
    t_start = time.time()
    opts = parse_args(sys.argv[1:])

    print("=" * 66)
    print("📈 股票布林轨(BOLL)计算与更新")
    print("=" * 66)

    conn = get_mysql_connection()
    if not conn:
        print("❌ 数据库连接失败")
        sys.exit(1)

    try:
        # ---------- 步骤1: 确定目标区间 ----------
        print("\n📅 步骤1: 确定目标日期区间...")
        latest = get_latest_trade_date(conn)
        if not latest:
            print("❌ stock_daily_t 无数据")
            return

        if opts["mode"] == "full":
            mode = "全量重建"
            start_date = end_date = None
        else:
            mode = "增量更新"
            start_date = opts["start"] or latest
            end_date = opts["end"] or latest
            if start_date > end_date:
                start_date, end_date = end_date, start_date

        std_name = "样本标准差(ddof=1,达通/同花顺口径)" if opts["ddof"] == 1 \
            else "总体标准差(ddof=0,tushare口径)"
        print(f"   模式: {mode}")
        print(f"   区间: {start_date or '全部'} ~ {end_date or '全部'}")
        print(f"   参数: WINDOW={WINDOW}, K={K_SIGMA}, {std_name}")
        print(f"   断档过滤: 缺失交易日<={opts['max_missing']}, "
              f"自然日跨度<={opts['max_span']}")

        # ---------- 步骤2: 建表 ----------
        print("\n🆕 步骤2: 确认表 boll_daily_t ...")
        ensure_table(conn)
        print("   ✅ 表已就绪")

        # ---------- 步骤3: 校准复权因子，识别需重算的股票 ----------
        print("\n🔍 步骤3: 读取最新复权因子并比对历史...")
        adj_last_map = load_adj_last(conn)
        stored_adj = load_stored_adj(conn)
        print(f"   ✅ 最新因子覆盖 {len(adj_last_map)} 只股票，"
              f"库内已有记录 {len(stored_adj)} 只")

        changed = {c for c, f in stored_adj.items()
                   if c in adj_last_map and abs(f - adj_last_map[c]) > 1e-9}
        if changed:
            print(f"   ⚠️ 检测到 {len(changed)} 只股票复权因子变化（除权除息），"
                  f"将全量重算其历史 BOLL")
        else:
            print("   ✅ 无复权因子变化")

        # ---------- 步骤4: 交易日历 ----------
        cal_end = end_date or get_latest_trade_date(conn)
        cal = get_market_calendar(conn)
        cal_ord = {d: i for i, d in enumerate(cal)}
        print(f"\n📆 步骤4: 交易日历 {len(cal)} 个交易日 "
              f"({cal[0]} ~ {cal[-1]})")

        # ---------- 步骤5: 分批计算 ----------
        codes_all = sorted(adj_last_map.keys())
        fetch_start = None
        if opts["mode"] != "full":
            fetch_start = get_fetch_start_date(conn, start_date, NEED_BARS)
            print(f"\n📥 步骤5: 分批计算（回看起点 {fetch_start}，"
                  f"每批 {BATCH_STOCKS} 只）...")
        else:
            print(f"\n📥 步骤5: 分批全量计算（每批 {BATCH_STOCKS} 只）...")

        totals = {"input": 0, "no_factor": 0, "no_adj_last": 0,
                  "short_window": 0, "gap_reject": 0, "zero_sd": 0,
                  "valid": 0, "written": 0, "rebuild_rows": 0}
        batches = [codes_all[i:i + BATCH_STOCKS]
                   for i in range(0, len(codes_all), BATCH_STOCKS)]
        t0 = time.time()

        for bi, batch in enumerate(batches, 1):
            df = load_daily(conn, batch, fetch_start, cal_end)
            if df.empty:
                continue

            # 因子变化股：清空其历史后全量重算；其余按区间增量
            rebuild = [c for c in batch if c in changed]
            if rebuild and opts["mode"] != "full":
                # 这些股票要按全历史重算，必须补读全历史（fetch_start 只回看 NEED_BARS 根，
                # 若直接用增量数据重写，删掉的历史将永久缺失）
                df_rebuild = load_daily(conn, rebuild, None, cal_end)
                if not df_rebuild.empty:
                    df = pd.concat([df[~df['ts_code'].isin(rebuild)], df_rebuild],
                                   ignore_index=True)
                delete_range(conn, rebuild, cal[0], cal[-1])

            out_all, st = compute_boll(
                df, adj_last_map, cal_ord, ddof=opts["ddof"],
                max_missing=opts["max_missing"], max_span=opts["max_span"])

            for k in ("input", "no_factor", "no_adj_last",
                      "short_window", "gap_reject", "zero_sd", "valid"):
                totals[k] += st[k]

            if out_all.empty:
                continue

            is_rebuild = out_all['ts_code'].isin(rebuild)
            n_written = upsert_boll(conn, out_all[~is_rebuild], start_date, end_date)
            n_rebuild = upsert_boll(conn, out_all[is_rebuild], None, None)
            totals["written"] += n_written
            totals["rebuild_rows"] += n_rebuild

            el = time.time() - t0
            print(f"   [{bi}/{len(batches)}] 股票 {len(batch)} 只 | 输入 {len(df)} 行 "
                  f"| 有效 {st['valid']} | 写入 {n_written + n_rebuild} | {el:.0f}s")

        # ---------- 步骤6: 汇总 ----------
        elapsed = time.time() - t_start
        print(f"\n📊 计算结果统计:")
        print("-" * 50)
        print(f"   输入行数:           {totals['input']}")
        print(f"   有效 BOLL 行数:      {totals['valid']}")
        print(f"   写入数据库行数:      {totals['written']}")
        if totals['rebuild_rows']:
            print(f"   因子变化重算行数:    {totals['rebuild_rows']}")
        print(f"   剔除-复权因子缺失:   {totals['no_factor']}")
        print(f"   剔除-无最新因子:     {totals['no_adj_last']}")
        print(f"   剔除-窗口不足20根:   {totals['short_window']}")
        print(f"   剔除-停牌断档超限:   {totals['gap_reject']}")
        print(f"   标准差为0(跳过%B):   {totals['zero_sd']}")
        print(f"   总耗时:             {elapsed:.1f} 秒")

        # ---------- 步骤7: 抽样校验 ----------
        chk = verify_sample(conn, start_date, end_date, opts["ddof"])
        if chk is not None:
            print(f"\n🧪 抽样校验（与 stock_daily_factor_t 的 boll_* 对比）:")
            print(chk.to_string(index=False))

        print(f"\n🎉 布林轨更新完成！")
    finally:
        close_connection(conn)


def verify_sample(conn, start_date, end_date, ddof, n=5):
    """抽样对比本表与 stock_daily_factor_t 的 boll 值，验证口径一致性。"""
    sql = f"""
        SELECT b.trade_date, b.ts_code,
               ROUND(b.boll_mid, 3) AS mid_calc,
               ROUND(f.boll_mid, 3) AS mid_ref,
               ROUND(b.boll_up, 3)  AS up_calc,
               ROUND(f.boll_upper, 3) AS up_ref
        FROM {TABLE} b
        JOIN stock_daily_factor_t f
          ON f.ts_code = b.ts_code AND f.trade_date = b.trade_date
        WHERE f.boll_mid IS NOT NULL
        {"AND b.trade_date BETWEEN %s AND %s" if start_date else ""}
        ORDER BY b.trade_date DESC, b.ts_code
        LIMIT {int(n)}
    """
    try:
        with conn.cursor() as cursor:
            cursor.execute(sql, ([start_date, end_date] if start_date else []))
            rows = cursor.fetchall()
        if not rows:
            return None
        df = pd.DataFrame(rows)
        # 观测宽度即可判断口径：样本标准差口径会系统性偏宽约 2.6%
        df['口径'] = '总体' if ddof == 0 else '样本'
        return df
    except Exception as e:
        print(f"   ⚠️ 校验查询跳过: {e}")
        return None


if __name__ == "__main__":
    main()

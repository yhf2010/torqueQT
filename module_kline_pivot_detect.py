#!/usr/bin/env python3
"""
中枢识别命令行入口

用法：
  python module_kline_pivot_detect.py --code 688213.SH
  python module_kline_pivot_detect.py --code 688213.SH --start 20250101 --end 20261127 --min-gap 4
  python module_kline_pivot_detect.py --all --min-bars 300 --out pivots.csv
  python module_kline_pivot_detect.py --all --save-db
"""

from __future__ import annotations

import argparse
import csv
import sys
from typing import List

from chan.core import Pivot, analyze
from chan.db import get_conn, list_codes, load_bars


def fmt_pivot(p: Pivot) -> str:
    return (
        f"  中枢{p.seq:<2} [{p.zd:>8.2f}, {p.zg:>8.2f}] "
        f"高度{p.height:>6.2f} {p.n_strokes:>2}笔 "
        f"{p.start_date}->{p.end_date} {p.state}/{p.trend}"
    )


def run_one(code: str, start, end, min_gap: int, verbose: bool = True,
            plot: bool = False, out_dir: str = "charts", conn=None) -> dict | None:
    bars = load_bars(code, start=start, end=end, conn=conn)
    if len(bars) < 60:
        if verbose:
            print(f"[跳过] {code} 样本不足 ({len(bars)} 根)")
        return None

    res = analyze(bars, min_gap=min_gap)

    if verbose:
        print(f"\n{'='*72}")
        print(f"{code}  {bars[0].date} ~ {bars[-1].date}  原始K线 {len(bars)} 根")
        print(f"{'='*72}")
        print(f"合并后K线 {len(res.merged)} 根 | 分型 {len(res.fenxing)} 个 | "
              f"笔 {len(res.strokes)} 段 | 中枢 {len(res.pivots)} 个")
        print(f"走势类型: {res.trend}")
        if res.pivots:
            print("\n中枢结构:")
            for p in res.pivots:
                print(fmt_pivot(p))
        if res.signals:
            print("\n买卖点信号:")
            for s in res.signals:
                print(f"  {s.kind:<2} @ {s.date} {s.price:>8.2f}  中枢{s.pivot_seq}  {s.note}")
        else:
            print("\n买卖点信号: 无（样本区间内未出现有效三类买卖点）")

    if plot:
        from chan.plot_svg import render_svg
        import os
        os.makedirs(out_dir, exist_ok=True)
        path = os.path.join(out_dir, f"{code}.svg")
        render_svg(bars, res, code, path)
        if verbose:
            print(f"\n图表已生成: {path}")

    return {
        "code": code,
        "first_date": bars[0].date,
        "last_date": bars[-1].date,
        "n_bars": len(bars),
        "n_merged": len(res.merged),
        "n_fenxing": len(res.fenxing),
        "n_strokes": len(res.strokes),
        "n_pivots": len(res.pivots),
        "trend": res.trend,
        "pivots": res.pivots,
        "signals": res.signals,
    }


def scan_all(min_bars: int, start, end, min_gap: int, out_csv: str, save_db: bool):
    conn = get_conn()
    codes = list_codes(conn, min_bars=min_bars)
    print(f"共 {len(codes)} 只股票满足样本量 >= {min_bars}，开始扫描…\n")

    rows = []
    stat = {"done": 0, "no_pivot": 0, "error": 0}

    for idx, code in enumerate(codes, 1):
        try:
            r = run_one(code, start, end, min_gap, verbose=False, conn=conn)
        except Exception as e:                       # noqa: BLE001
            stat["error"] += 1
            print(f"[错误] {code}: {e}")
            continue

        if not r:
            continue
        stat["done"] += 1
        if not r["pivots"]:
            stat["no_pivot"] += 1

        for p in r["pivots"]:
            rows.append({
                "ts_code": code,
                "pivot_seq": p.seq,
                "zd": round(p.zd, 3),
                "zg": round(p.zg, 3),
                "dd": round(p.dd, 3),
                "gg": round(p.gg, 3),
                "height": round(p.height, 3),
                "start_date": p.start_date,
                "end_date": p.end_date,
                "n_strokes": p.n_strokes,
                "state": p.state,
                "trend": p.trend,
                "n_pivots_total": r["n_pivots"],
                "trend_type": r["trend"],
            })

        if idx % 200 == 0:
            print(f"  进度 {idx}/{len(codes)}  已产出中枢 {len(rows)} 个")

    with open(out_csv, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()) if rows else ["ts_code"])
        w.writeheader()
        w.writerows(rows)

    print(f"\n完成：成功 {stat['done']} 只，无中枢 {stat['no_pivot']} 只，"
          f"异常 {stat['error']} 只")
    print(f"中枢记录 {len(rows)} 条 -> {out_csv}")

    if save_db and rows:
        save_to_db(conn, rows)
    conn.close()


def save_to_db(conn, rows: List[dict]):
    ddl = """
    CREATE TABLE IF NOT EXISTS chan_pivot_t (
        id BIGINT AUTO_INCREMENT PRIMARY KEY,
        ts_code VARCHAR(20) NOT NULL,
        pivot_seq INT NOT NULL,
        zd DOUBLE, zg DOUBLE, dd DOUBLE, gg DOUBLE,
        height DOUBLE,
        start_date VARCHAR(8), end_date VARCHAR(8),
        n_strokes INT,
        state VARCHAR(10), trend VARCHAR(10),
        n_pivots_total INT,
        trend_type VARCHAR(64),
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE KEY uk_code_seq (ts_code, pivot_seq),
        KEY idx_code (ts_code),
        KEY idx_date (end_date)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='缠论中枢识别结果'
    """
    with conn.cursor() as cur:
        cur.execute(ddl)
        cur.execute("TRUNCATE TABLE chan_pivot_t")
        cur.executemany(
            """
            INSERT INTO chan_pivot_t
            (ts_code, pivot_seq, zd, zg, dd, gg, height, start_date, end_date,
             n_strokes, state, trend, n_pivots_total, trend_type)
            VALUES (%(ts_code)s, %(pivot_seq)s, %(zd)s, %(zg)s, %(dd)s, %(gg)s,
                    %(height)s, %(start_date)s, %(end_date)s, %(n_strokes)s,
                    %(state)s, %(trend)s, %(n_pivots_total)s, %(trend_type)s)
            """,
            rows,
        )
    conn.commit()
    print(f"已写入 MySQL 表 chan_pivot_t：{len(rows)} 条")


def main():
    ap = argparse.ArgumentParser(description="缠论中枢识别")
    ap.add_argument("--code", help="股票代码，如 688213.SH")
    ap.add_argument("--all", action="store_true", help="全市场批量扫描")
    ap.add_argument("--start", help="起始日期 YYYYMMDD")
    ap.add_argument("--end", help="结束日期 YYYYMMDD")
    ap.add_argument("--min-gap", type=int, default=4,
                    help="笔的最小分型间隔，4=严格笔，3=宽松笔（默认4）")
    ap.add_argument("--min-bars", type=int, default=300, help="批量扫描的最少K线数")
    ap.add_argument("--out", default="chan_pivots.csv", help="批量扫描输出文件")
    ap.add_argument("--save-db", action="store_true", help="结果写入 MySQL")
    ap.add_argument("--plot", action="store_true", help="生成 SVG 结构图（仅 --code 模式）")
    ap.add_argument("--out-dir", default="charts", help="图表输出目录")
    args = ap.parse_args()

    if args.all:
        scan_all(args.min_bars, args.start, args.end, args.min_gap, args.out, args.save_db)
    elif args.code:
        run_one(args.code, args.start, args.end, args.min_gap, verbose=True,
                plot=args.plot, out_dir=args.out_dir)
    else:
        ap.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()

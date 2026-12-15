#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
补拉 stock_daily_t.qfq_adj_factor（复权因子）历史缺口。

背景
----
    update_stock_daily.py 逐日调用 tushare adj_factor 接口写 qfq_adj_factor。
    部分交易日该接口失败（日线接口成功），导致整日因子为空 —— 实测 173 个交易日、
    566,735 行缺失（2025-10 ~ 2026-05 区间为主），使前复权 BOLL 无法计算。

策略
----
    1. 扫描 stock_daily_t，找出存在 qfq_adj_factor 缺失的交易日；
    2. 按交易日调用 pro.adj_factor(trade_date=...) 拉取全市场因子；
    3. 先灌入中转表 tmp_adj_stage，再单条 UPDATE ... JOIN 批量回填，
       仅更新 qfq_adj_factor IS NULL 的行（不动已有值，幂等可重跑）；
    4. 每处理完一批打印进度，最后输出回填前后对比。

用法:
    python backfill_stock_daily_adj_factor.py              # 补全部缺口日
    python backfill_stock_daily_adj_factor.py --limit 3    # 只试 3 个交易日
    python backfill_stock_daily_adj_factor.py --dry-run    # 只列出缺口日，不写库
"""

import os
import sys
import time

import pandas as pd
import tushare as ts

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from module_mysql_connection import get_mysql_connection, close_connection

# 跨平台：强制本进程以 UTF-8 输出。Windows 下 stdout 重定向到文件时默认按 GBK 编码，
# 本脚本进度日志中的 emoji（✅❌📊 等）会触发 UnicodeEncodeError 导致回填中断。
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
os.environ.setdefault("PYTHONUTF8", "1")
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # 流被替换或不支持 reconfigure 时忽略
        pass

TOKEN = '228556619d635e28811329f4ecf6c70ae9ab57cc7a4e4d9b3b540ff3'
pro = ts.pro_api(TOKEN)

API_SLEEP = 0.35            # 接口调用间隔（秒），避免限频
CHUNK_UPSERT = 5000         # 单次 executemany 行数
STAGE_TABLE = "tmp_adj_stage"


def find_gap_dates(conn):
    """返回 [(trade_date, 缺失行数)]，按日期升序。"""
    sql = """
        SELECT trade_date, COUNT(*) AS nulls
        FROM stock_daily_t
        WHERE qfq_adj_factor IS NULL
        GROUP BY trade_date
        ORDER BY trade_date
    """
    with conn.cursor() as cursor:
        cursor.execute(sql)
        return [(r['trade_date'], r['nulls']) for r in cursor.fetchall()]


def count_nulls(conn):
    """当前因子缺失行数。"""
    with conn.cursor() as cursor:
        cursor.execute("SELECT COUNT(*) AS n FROM stock_daily_t WHERE qfq_adj_factor IS NULL")
        return cursor.fetchone()['n']


def ensure_stage_table(conn):
    """中转表：按 (ts_code, trade_date) 唯一，仅存放待回填的因子。"""
    with conn.cursor() as cursor:
        cursor.execute(f"""
            CREATE TABLE IF NOT EXISTS {STAGE_TABLE} (
                ts_code    VARCHAR(20) NOT NULL,
                trade_date VARCHAR(8)  NOT NULL,
                adj_factor DOUBLE      DEFAULT NULL,
                PRIMARY KEY (ts_code, trade_date)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)
        cursor.execute(f"TRUNCATE TABLE {STAGE_TABLE}")
    conn.commit()


def fetch_adj_factor(trade_date, retry=3):
    """拉取单个交易日全市场复权因子，失败重试。"""
    for i in range(retry):
        try:
            df = pro.adj_factor(trade_date=trade_date,
                                fields=['ts_code', 'trade_date', 'adj_factor'])
            if df is not None and not df.empty:
                return df
        except Exception as e:
            if i == retry - 1:
                print(f"      ⚠️ 接口异常: {e}")
            time.sleep(1.0 * (i + 1))
    return pd.DataFrame()


def stage_one_day(conn, trade_date):
    """拉取单个交易日因子并写入中转表（不做 UPDATE）。

    :return: 成功写入中转表的行数（0 表示接口无数据）
    """
    df = fetch_adj_factor(trade_date)
    if df.empty:
        return 0

    df = df[['ts_code', 'trade_date', 'adj_factor']].dropna(subset=['adj_factor'])
    data = [tuple(r) for r in df.itertuples(index=False, name=None)]

    sql = (f"INSERT INTO {STAGE_TABLE} (ts_code, trade_date, adj_factor) "
           f"VALUES (%s, %s, %s) ON DUPLICATE KEY UPDATE adj_factor = VALUES(adj_factor)")
    with conn.cursor() as cursor:
        for i in range(0, len(data), CHUNK_UPSERT):
            cursor.executemany(sql, data[i:i + CHUNK_UPSERT])
    conn.commit()
    return len(df)


def apply_stage(conn, start_date, end_date):
    """一次性把中转表的因子回填到 stock_daily_t（只补空值，不覆盖已有）。"""
    with conn.cursor() as cursor:
        updated = cursor.execute(f"""
            UPDATE stock_daily_t d
            JOIN {STAGE_TABLE} s
              ON s.ts_code = d.ts_code AND s.trade_date = d.trade_date
            SET d.qfq_adj_factor = s.adj_factor
            WHERE d.qfq_adj_factor IS NULL
              AND d.trade_date BETWEEN %s AND %s
        """, (start_date, end_date))
    conn.commit()
    return updated or 0


def main():
    args = sys.argv[1:]
    dry_run = '--dry-run' in args
    limit = None
    if '--limit' in args:
        i = args.index('--limit')
        limit = int(args[i + 1]) if i + 1 < len(args) else None

    t0 = time.time()
    print("=" * 66)
    print("🔧 补拉复权因子(qfq_adj_factor)历史缺口")
    print("=" * 66)

    conn = get_mysql_connection()
    if not conn:
        print("❌ 数据库连接失败")
        sys.exit(1)

    try:
        print("\n🔍 步骤1: 扫描缺口交易日...")
        gaps = find_gap_dates(conn)
        if not gaps:
            print("   ✅ 无缺口，无需补拉")
            return
        before = count_nulls(conn)
        total_null = before
        print(f"   ⚠️ 缺口交易日 {len(gaps)} 个，缺失行 {before:,}")
        print(f"   区间: {gaps[0][0]} ~ {gaps[-1][0]}")

        # 缺口最严重的几天先看一眼
        worst = sorted(gaps, key=lambda x: -x[1])[:5]
        print("   缺口 TOP5: " + ", ".join(f"{d}({n})" for d, n in worst))

        if dry_run:
            print("\n🚫 --dry-run 模式，仅列出不写库。缺口日清单:")
            print("   " + ", ".join(d for d, _ in gaps))
            return

        if limit:
            gaps = gaps[:limit]
            print(f"   ℹ️ --limit 生效，本次只处理 {len(gaps)} 个交易日")

        print("\n🧱 步骤2: 准备中转表...")
        ensure_stage_table(conn)
        print(f"   ✅ {STAGE_TABLE} 就绪")

        print(f"\n⬇️ 步骤3: 按交易日拉取因子并灌入中转表（间隔 {API_SLEEP}s）...")
        ok_days = fail_days = 0
        fetched_total = 0
        failed_list = []

        for i, (d, need) in enumerate(gaps, 1):
            rows = stage_one_day(conn, d)
            fetched_total += rows
            if rows == 0:
                fail_days += 1
                failed_list.append(d)
                print(f"   [{i}/{len(gaps)}] {d}: ❌ 接口无数据（需补 {need} 行）")
            else:
                ok_days += 1
                if i % 10 == 0 or i == len(gaps):
                    print(f"   [{i}/{len(gaps)}] ... {d}: 拉取 {rows} 行")
            time.sleep(API_SLEEP)

        print(f"\n🔗 步骤4: 一次性回填到 stock_daily_t ...")
        updated_total = apply_stage(conn, gaps[0][0], gaps[-1][0])
        print(f"   ✅ 回填 {updated_total:,} 行")

        after = count_nulls(conn)
        elapsed = time.time() - t0

        print(f"\n📊 回填结果:")
        print("-" * 50)
        print(f"   成功交易日:      {ok_days}")
        print(f"   失败交易日:      {fail_days}" + (f" -> {failed_list}" if failed_list else ""))
        print(f"   接口拉取总行数:  {fetched_total:,}")
        print(f"   实际回填行数:    {updated_total:,}")
        print(f"   缺失行数:        {total_null:,} -> {after:,} "
              f"(补齐 {total_null - after:,}，剩余占原缺失 {100*after/max(total_null,1):.2f}%)")
        print(f"   总耗时:          {elapsed:.1f} 秒")

        if after:
            print(f"\n   ⚠️ 仍有 {after:,} 行因子为空，多为 tushare 未覆盖的代码（退市/北证/异常代码）")
        print("\n🎉 复权因子补拉完成，建议随后执行: python update_stock_daily_boll.py full")
    finally:
        try:
            with conn.cursor() as cursor:
                cursor.execute(f"DROP TABLE IF EXISTS {STAGE_TABLE}")
            conn.commit()
        except Exception:
            pass
        close_connection(conn)


if __name__ == "__main__":
    main()

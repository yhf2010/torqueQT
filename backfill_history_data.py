#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
一键回补历史数据：按时间范围分组，依次调用各 update_xx.py / select_xx.py / report_xx.py。

数据按时效分为四组：
    长期组（默认最近 200 天）：指数/个股/ETF 等基础行情与技术指标
    中期组（默认最近  30 天）：股指期货、股票技术面因子
    短期组（默认最近   3 天）：基础信息快照、日度指标、市场总貌、持仓、涨跌统计
    处理组（无区间参数）  ：报表与选股策略，取库内最新数据计算

用法:
    python backfill_history_data.py                         # 默认按 200/30/3 天分组回补
    python backfill_history_data.py --long-days 200 --mid-days 30 --short-days 3
    python backfill_history_data.py --end 20251210          # 指定结束日期
    python backfill_history_data.py --trade-days            # 按交易日回溯
    python backfill_history_data.py --days 300              # 兼容旧调用：三组统一用 300 天
    python backfill_history_data.py --start 20250101 --end 20251210   # 指定精确区间（覆盖分组）
    python backfill_history_data.py --only update_stock_daily.py,update_etf_daily.py
    python backfill_history_data.py --skip update_stock_sharehold_top10.py
    python backfill_history_data.py --fail-fast             # 任一步失败立即停止（默认失败继续）
    python backfill_history_data.py --retry-interval 180    # 单步失败每 3 分钟重试直至成功（默认）
    python backfill_history_data.py --max-retries 3        # 单步最多尝试 3 次，仍失败则记为 FAIL
    python backfill_history_data.py --retry-interval 0      # 关闭重试，失败即跳过
    python backfill_history_data.py --dry-run               # 只打印执行计划
"""

import argparse
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

# 跨平台：强制本进程与所有子脚本以 UTF-8 输出/写日志。
# Windows 默认 locale 为 GBK，本脚本与各 update/select/report 子脚本都大量打印
# emoji（✅❌📊🎉 等），一旦 stdout 被重定向到文件会抛 UnicodeEncodeError 中断回补。
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
os.environ.setdefault("PYTHONUTF8", "1")
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # 流被替换或不支持 reconfigure 时忽略
        pass

BASE_DIR = Path(__file__).resolve().parent
LOG_ROOT = BASE_DIR / "backfill_logs"

# 各组默认回补天数
DEFAULT_LONG_DAYS = 200
DEFAULT_MID_DAYS = 30
DEFAULT_SHORT_DAYS = 3


class Step:
    """一个待执行的脚本步骤。bucket 标识所属时间分组：long/mid/short/None(处理组)。"""

    def __init__(self, script, desc, args_fn, note="", bucket=None):
        self.script = script
        self.desc = desc
        self.args_fn = args_fn
        self.note = note
        self.bucket = bucket

    def args(self, ctx):
        return [str(a) for a in self.args_fn(ctx)]


def build_steps():
    """按依赖顺序与时间分组定义步骤。

    分组：
      long  —— 拉取最近 N 天（默认 200）
      mid   —— 拉取最近 N 天（默认 30）
      short —— 更新最近 N 天（默认 3）
      None  —— 数据处理脚本，无区间参数，取库内最新数据
    """
    return [
        # ── 长期组：拉取最近 200 天 ──────────────────────────────────────
        Step("update_stock_index_daily.py", "指数日线（清表后全量重建）",
             lambda c: [], "该脚本清空表后拉全量历史，区间参数不适用", bucket="long"),
        Step("update_rzrq_ye_daily.py", "融资融券余额",
             lambda c: [], "脚本固定取最近 600 行（沪深两市各一条/日）", bucket="long"),
        Step("update_stock_daily.py", "个股日线",
             lambda c: [c.start_long, c.end], bucket="long"),
        Step("update_stock_daily_ma5_ma30.py", "个股 MA5/MA30 打标",
             lambda c: [c.start_long, c.end], bucket="long"),
        Step("update_stock_daily_boll.py", "个股布林轨 BOLL",
             lambda c: [c.start_long, c.end], "脚本内部自动向前回看 20 根K线", bucket="long"),
        Step("update_market_index_daily.py", "核心指数日 K 线",
             lambda c: [c.start_long, c.end], bucket="long"),
        Step("update_etf_daily.py", "ETF 日线行情",
             lambda c: [c.start_long, c.end], bucket="long"),

        # ── 中期组：拉取最近 30 天 ───────────────────────────────────────
        Step("update_stock_index_future_daily.py", "股指期货日线（清表后全量重建）",
             lambda c: [], "该脚本清空表后拉全量历史，区间参数不适用", bucket="mid"),
        Step("update_stock_daily_factor.py", "股票技术面因子",
             lambda c: [c.start_mid, c.end], bucket="mid"),

        # ── 短期组：更新最近 3 天 ────────────────────────────────────────
        Step("update_stock_info_daily.py", "股票基础信息（最新快照）",
             lambda c: [], "读取本地 CSV 快照，无历史概念", bucket="short"),
        Step("update_stock_daily_basic_info_daily.py", "个股日度基础指标",
             lambda c: [c.start_short, c.end], bucket="short"),
        Step("update_stock_daily_short_strength.py", "全市场短线强弱得分",
             lambda c: ["--start", c.start_short, "--end", c.end], bucket="short"),
        Step("update_exchange_market_overview.py", "沪深交易所市场总貌（最新交易日）",
             lambda c: [], "仅采集当日/最新交易日数据", bucket="short"),
        Step("update_cffex_position.py", "中金所股指期货持仓",
             lambda c: ["--start", c.start_short, "--end", c.end], bucket="short"),
        Step("update_index_breadth.py", "核心宽基成分股涨跌统计",
             lambda c: [c.breadth_days], "参数为最近 N 个交易日", bucket="short"),

        # ── 处理组：数据处理脚本（取最新数据，无区间参数）──────────────────
        Step("report_market_overview_metrix.py", "大盘概览指标报表",
             lambda c: [], bucket=None),
        Step("calc_industry_heat_daily.py", "行业热度报表",
             lambda c: [], bucket=None),
        Step("select_newhigh_in_120d.py", "近120日区间突破策略",
             lambda c: [], bucket=None),
        Step("select_limitup_1d.py", "当日涨停股票策略",
             lambda c: [], bucket=None),
        Step("select_2wave_daily.py", "二浪日线选股策略",
             lambda c: [], bucket=None),
        Step("select_bottom_bounce.py", "底部反弹选股策略",
             lambda c: [], bucket=None),
        Step("select_ma30_smooth_40d.py", "40日ma30走平选股策略",
             lambda c: [], bucket=None),
    ]


def parse_date(text):
    return datetime.strptime(text, "%Y%m%d").date()


def trade_day_start(end_date, days):
    """从库内 stock_daily_t 取最近 N 个交易日的最早日期；不足则返回 None。"""
    try:
        from module_mysql_connection import get_mysql_connection, close_connection
        conn = get_mysql_connection()
        if not conn:
            return None
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT DISTINCT trade_date FROM stock_daily_t "
                    "WHERE trade_date <= %s ORDER BY trade_date DESC LIMIT %s",
                    (end_date.strftime("%Y%m%d"), days))
                rows = cur.fetchall()
        finally:
            close_connection(conn)
        if len(rows) >= days:
            first = rows[-1]
            return str(first["trade_date"] if isinstance(first, dict) else first[0])
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ 读取交易日历失败，回退为自然日计算: {e}")
    return None


def compute_start(end_date, days, trade_days):
    """根据结束日期与天数计算开始日期（trade_days=True 时从库内取交易日）。"""
    if trade_days:
        start_str = trade_day_start(end_date, days)
        if start_str:
            return parse_date(start_str)
        print(f"⚠️ 库内交易日不足 {days} 个，按自然日回退")
        return end_date - timedelta(days=int(days * 1.5))
    return end_date - timedelta(days=days)


def build_context(args):
    """计算各组回补区间及派生参数。"""
    end = parse_date(args.end) if args.end else datetime.now().date()

    # --days 显式指定时作为全局天数覆盖三组（向后兼容旧调用与部署脚本）
    if args.days is not None:
        long_days = mid_days = short_days = args.days
    else:
        long_days = args.long_days
        mid_days = args.mid_days
        short_days = args.short_days

    if args.start:
        start = parse_date(args.start)
        if start > end:
            raise SystemExit(f"❌ 开始日期 {args.start} 晚于结束日期 {end:%Y%m%d}")
        start_long = start_mid = start_short = start
    else:
        start_long = compute_start(end, long_days, args.trade_days)
        start_mid = compute_start(end, mid_days, args.trade_days)
        start_short = compute_start(end, short_days, args.trade_days)

    class Ctx:
        pass

    ctx = Ctx()
    ctx.end = end.strftime("%Y%m%d")
    ctx.start_long = start_long.strftime("%Y%m%d")
    ctx.start_mid = start_mid.strftime("%Y%m%d")
    ctx.start_short = start_short.strftime("%Y%m%d")
    ctx.long_days = long_days
    ctx.mid_days = mid_days
    ctx.short_days = short_days
    ctx.breadth_days = min(1200, short_days)  # index_breadth 取最近 N 个交易日
    return ctx


def bucket_title(bucket, ctx):
    if bucket == "long":
        return f"━━━ 拉取最近 {ctx.long_days} 天的数据（{ctx.start_long} ~ {ctx.end}）━━━"
    if bucket == "mid":
        return f"━━━ 拉取最近 {ctx.mid_days} 天的数据（{ctx.start_mid} ~ {ctx.end}）━━━"
    if bucket == "short":
        return f"━━━ 更新最近 {ctx.short_days} 天的数据（{ctx.start_short} ~ {ctx.end}）━━━"
    return "━━━ 执行数据处理脚本（取最新数据）━━━"


def tail_file(path, lines=15):
    try:
        content = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(content[-lines:])
    except Exception:  # noqa: BLE001
        return ""


def run_step_once(cmd, log_path, attempt, args, child_env):
    """执行单次脚本，返回退出码（超时 -9，启动异常 -1）。

    重试时追加写入同一日志文件，保留每次尝试的完整输出，便于定位间歇性失败。
    """
    try:
        with open(log_path, "w" if attempt == 1 else "a", encoding="utf-8") as f:
            f.write(f"# 命令: {' '.join(cmd)}（第 {attempt} 次执行）\n\n")
            f.flush()
            proc = subprocess.run(cmd, cwd=str(BASE_DIR), stdout=f,
                                  stderr=subprocess.STDOUT,
                                  timeout=args.timeout or None, env=child_env)
            return proc.returncode
    except subprocess.TimeoutExpired:
        print(f"    ⏱ 超时（>{args.timeout}s），日志: {log_path}")
        return -9
    except Exception as e:  # noqa: BLE001
        print(f"    ❌ 启动失败: {e}")
        return -1


def main():
    parser = argparse.ArgumentParser(
        description="一键回补历史数据：按时间范围分组调用各 update/select/report 脚本")
    parser.add_argument("--long-days", type=int, default=DEFAULT_LONG_DAYS,
                        help=f"长期组回补天数（默认 {DEFAULT_LONG_DAYS}）")
    parser.add_argument("--mid-days", type=int, default=DEFAULT_MID_DAYS,
                        help=f"中期组回补天数（默认 {DEFAULT_MID_DAYS}）")
    parser.add_argument("--short-days", type=int, default=DEFAULT_SHORT_DAYS,
                        help=f"短期组回补天数（默认 {DEFAULT_SHORT_DAYS}）")
    parser.add_argument("--days", type=int, default=None,
                        help="全局回补天数（指定后覆盖长/中/短期三组，兼容旧调用）")
    parser.add_argument("--trade-days", action="store_true",
                        help="将天数视为交易日（从库内 stock_daily_t 取）")
    parser.add_argument("--start", help="开始日期 YYYYMMDD（指定后覆盖各组 start）")
    parser.add_argument("--end", help="结束日期 YYYYMMDD（默认今天）")
    parser.add_argument("--only", help="只执行指定脚本，逗号分隔（支持文件名/去后缀名）")
    parser.add_argument("--skip", help="跳过指定脚本，逗号分隔")
    parser.add_argument("--fail-fast", action="store_true",
                        help="任一步失败立即停止（默认失败后按 --retry-interval 重试）")
    parser.add_argument("--timeout", type=int, default=0,
                        help="单步超时秒数（0=不限制）")
    parser.add_argument("--retry-interval", type=int, default=180,
                        help="单步失败后的重试间隔秒数（默认 180；0=不重试）")
    parser.add_argument("--max-retries", type=int, default=0,
                        help="单步最多尝试次数（默认 0=一直重试直至成功）")
    parser.add_argument("--python", default=sys.executable,
                        help="执行脚本所用 Python 解释器（默认当前解释器）")
    parser.add_argument("--dry-run", action="store_true", help="只打印执行计划")
    args = parser.parse_args()

    ctx = build_context(args)
    steps = build_steps()

    only = {s.strip() for s in (args.only or "").split(",") if s.strip()}
    skip = {s.strip() for s in (args.skip or "").split(",") if s.strip()}

    def matched(step, names):
        return step.script in names or step.script[:-3] in names

    if only:
        steps = [s for s in steps if matched(s, only)]
    if skip:
        steps = [s for s in steps if not matched(s, skip)]

    total = len(steps)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_dir = LOG_ROOT / f"backfill_{ts}"

    print("=" * 88)
    print("📥 历史数据回补任务（按时间范围分组）")
    print(f"   结束日期: {ctx.end}  "
          f"| 长期 {ctx.long_days}天 {ctx.start_long}~{ctx.end}  "
          f"| 中期 {ctx.mid_days}天 {ctx.start_mid}~{ctx.end}  "
          f"| 短期 {ctx.short_days}天 {ctx.start_short}~{ctx.end}")
    print(f"   步骤数量: {total}")
    print(f"   日志目录: {log_dir}")
    print(f"   解释器  : {args.python}")
    print("=" * 88)

    last_bucket = object()
    for i, step in enumerate(steps, 1):
        if step.bucket != last_bucket:
            print(f"\n{bucket_title(step.bucket, ctx)}")
            last_bucket = step.bucket
        print(f"  {i:>2}. {step.desc} ({step.script})"
              + (f"  [参数: {' '.join(step.args(ctx))}]" if step.args(ctx) else "")
              + (f"  {step.note}" if step.note else ""))

    if args.dry_run:
        print("\n--dry-run：仅展示计划，未执行。")
        return 0

    log_dir.mkdir(parents=True, exist_ok=True)
    results = []
    begin = time.time()

    for i, step in enumerate(steps, 1):
        script_path = BASE_DIR / step.script
        cmd = [args.python, str(script_path)] + step.args(ctx)
        log_path = log_dir / f"{i:02d}_{step.script.replace('.py', '')}.log"
        print(f"\n[{i}/{total}] ▶ {step.desc} ({step.script})")

        if not script_path.exists():
            print(f"    ⏭ 跳过：文件不存在 {script_path}")
            results.append((i, step, "SKIP", 0.0, log_path))
            continue

        # 显式把 UTF-8 传给子脚本：其 stdout 已重定向到日志文件，Windows 下若不指定
        # 会按 GBK 编码，子脚本打印 emoji 时直接崩溃（日志里只剩 traceback）。
        child_env = dict(os.environ)
        child_env["PYTHONIOENCODING"] = "utf-8"
        child_env["PYTHONUTF8"] = "1"

        # 单步失败重试：默认每 --retry-interval 秒（180s）重试直至成功；
        # --fail-fast、--retry-interval 0 或达到 --max-retries 时停止重试。
        step_started = time.time()
        attempt = 0
        while True:
            attempt += 1
            code = run_step_once(cmd, log_path, attempt, args, child_env)
            if code == 0:
                break
            if args.fail_fast or args.retry_interval <= 0:
                break
            if args.max_retries and attempt >= args.max_retries:
                print(f"    ⏹ 已尝试 {attempt} 次（--max-retries={args.max_retries}），停止重试")
                break
            tail = tail_file(log_path)
            if tail:
                print("    ---- 日志尾部 ----")
                for line in tail.splitlines():
                    print(f"    {line}")
            print(f"    ↩ 第 {attempt} 次失败（exit={code}），"
                  f"{args.retry_interval} 秒后重试 ...")
            time.sleep(args.retry_interval)

        elapsed = time.time() - step_started
        if code == 0:
            status = "OK"
            print(f"    ✅ 完成，耗时 {elapsed:.1f}s"
                  + (f"（共尝试 {attempt} 次）" if attempt > 1 else ""))
        else:
            status = "FAIL"
            print(f"    ❌ 失败（exit={code}），耗时 {elapsed:.1f}s，日志: {log_path}")
            tail = tail_file(log_path)
            if tail:
                print("    ---- 日志尾部 ----")
                for line in tail.splitlines():
                    print(f"    {line}")
            if args.fail_fast:
                results.append((i, step, status, elapsed, log_path))
                print("\n--fail-fast：已停止后续步骤。")
                break
        results.append((i, step, status, elapsed, log_path))

    wait = time.time() - begin
    print("\n" + "=" * 88)
    print("📊 执行结果汇总")
    print("=" * 88)
    ok = sum(1 for r in results if r[2] == "OK")
    fail = sum(1 for r in results if r[2] == "FAIL")
    skip_n = sum(1 for r in results if r[2] == "SKIP")
    for i, step, status, elapsed, log_path in results:
        flag = {"OK": "✅", "FAIL": "❌", "SKIP": "⏭"}[status]
        print(f"  {flag} {i:>2}. {step.desc:<28} {step.script:<44} {elapsed:>8.1f}s")
    print(f"\n   成功 {ok} / 失败 {fail} / 跳过 {skip_n}，总耗时 {wait:.1f}s")
    print(f"   日志目录: {log_dir}")

    if fail:
        print("   ⚠️ 存在失败步骤，可单独重跑对应脚本排查。")
        return 1
    print("   🎉 全部完成")
    return 0


if __name__ == "__main__":
    sys.exit(main())

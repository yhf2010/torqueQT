#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
等权组合「真回测」：T+1 开盘买入、固定持有 N 个交易日、日频资金曲线。

与旧版「事后极值回填」的区别：
  - 买入价是 T+1 开盘价（不是 T 日收盘价），卖出价是持有满 N 日当天的收盘价；
  - 计算每日 mark-to-market 净值（现金 + 持仓市值），可算最大回撤、夏普、年化；
  - 计入交易成本（佣金+印花税+滑点，买卖分别可配），涨停开盘买不进自动跳过；
  - 资金按 N 个槽位轮动：每个信号日投入 总资金/N，当日多只信号等权分配。

数据来源：选股记录来自 strategy_selected_stock_daily_t（selected=1），
  行情来自 stock_daily_t（优先）+ stock_history_data/stock_data_train_*.csv（补齐），
  基准与交易日历来自 stock_history_data/index_data_train_*.csv（默认沪深300）。

用法：
  python backtest_portfolio_equity.py                        # 默认持有 5 日、全策略
  python backtest_portfolio_equity.py --hold 10 --strategy 波浪
  python backtest_portfolio_equity.py --start 20261113 --end 20261229 --hold 3
"""

import argparse
import base64
import io
import os
import sys
from bisect import bisect_right
from datetime import datetime, timedelta

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib import rcParams

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from module_mysql_connection import get_mysql_connection, close_connection
from module_stock_price_source import load_index_series, load_price_panel

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(BASE_DIR, 'backtest_result')
BENCHMARK_CODE = '000300.SH'      # 基准：沪深300
CALENDAR_CODE = '000001.SH'       # 交易日历：上证指数
LIMIT_UP_OPEN = 1.095             # T+1 开盘涨幅≥9.5% 视为涨停买不进

rcParams['font.sans-serif'] = ['Arial Unicode MS', 'Heiti TC', 'PingFang SC', 'Microsoft YaHei', 'SimHei']
rcParams['axes.unicode_minus'] = False

PALETTE = ['#2563eb', '#f59e0b', '#10b981', '#ef4444', '#8b5cf6', '#0ea5e9', '#64748b', '#22c55e']


# ----------------------------------------------------------------------
# 读入选股信号
# ----------------------------------------------------------------------
def load_signals(cursor, start_date, end_date, strategy_like):
    sql = ("SELECT ts_code, selected_date, GROUP_CONCAT(DISTINCT strategy) AS strategies "
           "FROM strategy_selected_stock_daily_t WHERE selected=1")
    params = []
    if start_date:
        sql += " AND selected_date >= %s"
        params.append(start_date)
    if end_date:
        sql += " AND selected_date <= %s"
        params.append(end_date)
    if strategy_like:
        sql += " AND strategy LIKE %s"
        params.append('%' + strategy_like + '%')
    sql += " GROUP BY ts_code, selected_date ORDER BY selected_date, ts_code"
    cursor.execute(sql, params)
    signals, strat_of = {}, {}
    for r in cursor.fetchall():
        d = int(r['selected_date'])
        signals.setdefault(d, []).append(r['ts_code'])
        strat_of[(r['ts_code'], d)] = r['strategies'] or ''
    return signals, strat_of


# ----------------------------------------------------------------------
# 回测主体
# ----------------------------------------------------------------------
def run_backtest(signals, strat_of, panel, calendar, hold, capital, buy_cost, sell_cost,
                 max_weight=0.10):
    price = {}
    for code, (dates, opens, closes) in panel.items():
        for d, o, c in zip(dates, opens, closes):
            price[(code, int(d))] = (float(o), float(c))

    # 每只股票的收盘价序列（用于停牌时取「最后已知收盘价」与涨停判定）
    closes_by_code = {code: (dates.tolist(), closes.tolist())
                      for code, (dates, _, closes) in panel.items()}

    def last_close(code, upto):
        arr = closes_by_code.get(code)
        if not arr:
            return None
        dates, closes = arr
        pos = bisect_right(dates, upto) - 1
        return closes[pos] if pos >= 0 else None

    slot_budget = capital / hold
    cash = capital
    positions = []
    held = {}                      # code -> 持仓笔数（同一股票不重复加仓）
    trades = []
    curve = []
    stat_skip_no_price = stat_skip_limit = 0
    last_price = {}

    for i, d in enumerate(calendar):
        # 1) 开盘买入：昨日收盘产生的信号，今日开盘价成交
        if i > 0 and calendar[i - 1] in signals:
            codes = [c for c in signals[calendar[i - 1]] if held.get(c, 0) == 0]
            if codes:
                per = slot_budget / len(codes)
                if max_weight > 0:
                    # 单只上限：避免当日只有 1~2 只信号时仓位过度集中
                    per = min(per, capital * max_weight)
                for code in codes:
                    px = price.get((code, d))
                    if px is None or px[0] <= 0:
                        stat_skip_no_price += 1
                        continue
                    prev = last_close(code, calendar[i - 1])
                    if prev and px[0] >= prev * LIMIT_UP_OPEN:
                        stat_skip_limit += 1
                        continue
                    amount = min(per, cash)
                    if amount < 1.0:
                        continue
                    shares = amount * (1 - buy_cost) / px[0]
                    cash -= amount
                    positions.append({
                        'code': code, 'shares': shares,
                        'entry_date': d, 'entry_i': i, 'exit_i': i + hold - 1,
                        'entry_px': px[0], 'amount': amount,
                        'signal_date': calendar[i - 1],
                        'strategy': strat_of.get((code, calendar[i - 1]), ''),
                    })
                    held[code] = held.get(code, 0) + 1

        # 2) 收盘卖出：持有满 N 个交易日（停牌无法成交则顺延到下一个有价日）
        for pos in list(positions):
            if pos['exit_i'] > i:
                continue
            px = price.get((pos['code'], d))
            if px is None:
                continue
            shares = pos['shares']
            cash += shares * px[1] * (1 - sell_cost)
            trades.append({
                'strategy': pos['strategy'], 'ts_code': pos['code'],
                'signal_date': pos['signal_date'], 'entry_date': pos['entry_date'],
                'entry_price': pos['entry_px'], 'exit_date': d, 'exit_price': px[1],
                'shares': shares,
                'hold_days': i - pos['entry_i'] + 1,
                'pnl': shares * px[1] * (1 - sell_cost) - pos['amount'],
                'ret_pct': (shares * px[1] * (1 - sell_cost) / pos['amount'] - 1) * 100,
                'status': 'closed',
            })
            held[pos['code']] -= 1
            positions.remove(pos)

        # 3) 收盘 mark-to-market
        for code, (dates, _, closes) in panel.items():
            pos = bisect_right(dates, d) - 1
            if pos >= 0:
                last_price[code] = float(closes[pos])
        mv = sum(p['shares'] * last_price.get(p['code'], p['entry_px']) for p in positions)
        curve.append({'date': d, 'equity': cash + mv, 'position_value': mv, 'cash': cash})

    # 期末未平仓的按最后收盘价估值，单独标注
    for pos in positions:
        px_close = last_price.get(pos['code'], pos['entry_px'])
        trades.append({
            'strategy': pos['strategy'], 'ts_code': pos['code'],
            'signal_date': pos['signal_date'], 'entry_date': pos['entry_date'],
            'entry_price': pos['entry_px'], 'exit_date': calendar[-1],
            'exit_price': px_close, 'shares': pos['shares'],
            'hold_days': len(calendar) - pos['entry_i'],
            'pnl': pos['shares'] * px_close - pos['amount'],
            'ret_pct': (pos['shares'] * px_close / pos['amount'] - 1) * 100,
            'status': 'open(期末估值)',
        })

    return curve, trades, {'skip_no_price': stat_skip_no_price, 'skip_limit': stat_skip_limit}


def compute_metrics(curve, trades, capital):
    eq = pd.DataFrame(curve)
    eq['ret'] = eq['equity'].pct_change().fillna(0)
    ret_total = eq['equity'].iloc[-1] / capital - 1
    n_days = len(eq)
    ann = (1 + ret_total) ** (250.0 / max(n_days, 1)) - 1
    vol = eq['ret'].std(ddof=0) * np.sqrt(250)
    sharpe = (eq['ret'].mean() * 250) / vol if vol > 0 else 0.0
    peak = eq['equity'].cummax()
    dd = eq['equity'] / peak - 1
    closed = [t for t in trades if t['status'] == 'closed']
    wins = [t for t in closed if t['pnl'] > 0]
    losses = [t for t in closed if t['pnl'] <= 0]
    profit_factor = (sum(t['pnl'] for t in wins) / abs(sum(t['pnl'] for t in losses))
                     if losses and sum(t['pnl'] for t in losses) != 0 else float('inf'))
    return {
        'days': n_days,
        'total_return': ret_total,
        'annual_return': ann,
        'max_drawdown': float(dd.min()),
        'volatility': float(vol),
        'sharpe': float(sharpe),
        'trades': len(closed),
        'open_trades': len(trades) - len(closed),
        'win_rate': (len(wins) / len(closed)) if closed else 0.0,
        'avg_ret': float(np.mean([t['ret_pct'] for t in closed])) if closed else 0.0,
        'avg_hold': float(np.mean([t['hold_days'] for t in closed])) if closed else 0.0,
        'profit_factor': float(profit_factor),
    }, eq, dd


def strategy_summary(trades):
    rows = {}
    for t in trades:
        for s in [x.strip() for x in (t['strategy'] or '').split(',') if x.strip()]:
            r = rows.setdefault(s, {'n': 0, 'win': 0, 'ret': []})
            r['n'] += 1
            r['win'] += 1 if t['pnl'] > 0 else 0
            r['ret'].append(t['ret_pct'])
    out = []
    for s, r in rows.items():
        out.append({'strategy': s, 'n': r['n'],
                    'win_rate': r['win'] / r['n'],
                    'avg_ret': float(np.mean(r['ret']))})
    return sorted(out, key=lambda x: x['avg_ret'], reverse=True)


# ----------------------------------------------------------------------
# 图表与报告
# ----------------------------------------------------------------------
def fig_b64(fig):
    buf = io.BytesIO()
    fig.savefig(buf, format='png', dpi=140, bbox_inches='tight')
    plt.close(fig)
    return base64.b64encode(buf.getvalue()).decode('ascii')


def make_charts(eq, dd, trades, bench_norm, hold):
    imgs = {}
    fig, ax = plt.subplots(figsize=(10, 4))
    ax.plot(eq['date'].astype(str), eq['equity'] / eq['equity'].iloc[0] * 100 - 100,
            lw=1.8, color='#2563eb', label='策略组合（净收益 %）')
    if bench_norm is not None:
        ax.plot(eq['date'].astype(str), bench_norm, lw=1.3, color='#94a3b8', label='沪深300')
    ax.axhline(0, color='#cbd5e1', lw=0.8)
    step = max(len(eq) // 10, 1)
    ax.set_xticks(range(0, len(eq), step))
    ax.set_xticklabels([str(d) for d in eq['date'][::step]], rotation=0, fontsize=8)
    ax.set_title('等权组合净值曲线（T+1 开盘买入，持有 %d 日）' % hold, fontsize=12)
    ax.grid(ls=':', alpha=0.35)
    ax.legend(frameon=False)
    for s in ('top', 'right'):
        ax.spines[s].set_visible(False)
    imgs['equity'] = fig_b64(fig)

    fig, ax = plt.subplots(figsize=(10, 2.6))
    ax.fill_between(range(len(dd)), dd * 100, 0, color='#ef4444', alpha=0.35)
    ax.plot(range(len(dd)), dd * 100, color='#dc2626', lw=1.2)
    ax.set_title('组合回撤（%）', fontsize=11)
    ax.grid(ls=':', alpha=0.35)
    for s in ('top', 'right'):
        ax.spines[s].set_visible(False)
    imgs['dd'] = fig_b64(fig)

    rets = [t['ret_pct'] for t in trades]
    fig, ax = plt.subplots(figsize=(6.4, 3.2))
    ax.hist(rets, bins=min(40, max(10, len(rets) // 3)), color='#2563eb', alpha=0.75)
    ax.axvline(0, color='#0f172a', lw=1)
    ax.axvline(np.mean(rets) if rets else 0, color='#f59e0b', ls='--', lw=1.2,
               label='均值 %.2f%%' % (np.mean(rets) if rets else 0))
    ax.set_title('单笔交易收益分布（%）', fontsize=11)
    ax.legend(frameon=False, fontsize=9)
    ax.grid(ls=':', alpha=0.35)
    for s in ('top', 'right'):
        ax.spines[s].set_visible(False)
    imgs['hist'] = fig_b64(fig)
    return imgs


def write_report(path, args, metrics, srows, imgs, extra):
    rows = ''.join(
        '<tr><td class="name">%s</td><td>%d</td><td>%s</td><td class="%s">%+.2f%%</td></tr>'
        % (r['strategy'], r['n'], '%.1f%%' % (r['win_rate'] * 100),
           'pos' if r['avg_ret'] > 0 else 'neg', r['avg_ret']) for r in srows)
    html = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<title>等权组合回测报告（持有 {hold} 日）</title>
<style>
body{{margin:0;background:#f8fafc;color:#0f172a;font:14px/1.7 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif}}
.wrap{{max-width:1080px;margin:0 auto;padding:30px 22px 60px}}
h1{{font-size:24px;margin:0 0 4px}} .sub{{color:#475569;margin-bottom:20px}}
.grid{{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:18px 0}}
.card{{background:#fff;border:1px solid #e2e8f0;border-radius:12px;padding:12px 14px}}
.card .k{{color:#64748b;font-size:12px}} .card .v{{font-size:19px;font-weight:600;margin-top:2px}}
h2{{font-size:16px;margin:28px 0 10px;padding-left:9px;border-left:4px solid #2563eb}}
table{{width:100%;border-collapse:collapse;background:#fff;border:1px solid #e2e8f0;border-radius:10px;overflow:hidden;font-size:13px}}
th,td{{padding:8px 10px;border-bottom:1px solid #e2e8f0;text-align:right}}
th{{background:#f1f5f9;color:#475569}} th:first-child,td:first-child,td.name{{text-align:left}}
td.pos{{color:#dc2626}} td.neg{{color:#16a34a}}
figure{{margin:16px 0;background:#fff;border:1px solid #e2e8f0;border-radius:12px;padding:8px}}
img{{width:100%;display:block}}
.note{{background:#fff;border:1px solid #e2e8f0;border-left:4px solid #f59e0b;border-radius:10px;padding:10px 14px;color:#475569}}
</style></head><body><div class="wrap">
<h1>等权组合回测报告</h1>
<div class="sub">{period} ｜ 持有 {hold} 个交易日 ｜ 初始资金 {capital} ｜ 单边成本 买 {bc}bp / 卖 {sc}bp</div>
<div class="grid">
<div class="card"><div class="k">总收益率</div><div class="v">{tr}</div></div>
<div class="card"><div class="k">最大回撤</div><div class="v">{mdd}</div></div>
<div class="card"><div class="k">夏普（年化）</div><div class="v">{sharpe}</div></div>
<div class="card"><div class="k">单笔胜率 / 笔数</div><div class="v">{win} / {n}</div></div>
</div>
<h2>净值曲线</h2>
<figure><img src="data:image/png;base64,{img_eq}"></figure>
<figure><img src="data:image/png;base64,{img_dd}"></figure>
<h2>单笔收益分布</h2>
<figure><img src="data:image/png;base64,{img_hist}"></figure>
<h2>按策略拆分（同一笔可属多个策略）</h2>
<table><thead><tr><th>策略</th><th>笔数</th><th>胜率</th><th>平均单笔收益</th></tr></thead>
<tbody>{rows}</tbody></table>
<h2>口径与局限</h2>
<div class="note">
{extra}
</div>
</div></body></html>""".format(
        hold=args.hold, period=args.period,
        capital='{:,.0f}'.format(args.capital), bc=args.buy_cost_bps, sc=args.sell_cost_bps,
        tr='%+.2f%%' % (metrics['total_return'] * 100),
        mdd='%.2f%%' % (metrics['max_drawdown'] * 100),
        sharpe='%.2f' % metrics['sharpe'],
        win='%.1f%%' % (metrics['win_rate'] * 100), n=metrics['trades'],
        img_eq=imgs['equity'], img_dd=imgs['dd'], img_hist=imgs['hist'],
        rows=rows, extra=extra)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(html)


def main():
    ap = argparse.ArgumentParser(description='等权组合真实回测（T+1 开盘买入，固定持有 N 日）')
    ap.add_argument('--start', default=None, help='信号起始日 YYYYMMDD')
    ap.add_argument('--end', default=None, help='信号结束日 YYYYMMDD')
    ap.add_argument('--hold', type=int, default=5, help='固定持有交易日数（默认 5）')
    ap.add_argument('--strategy', default=None, help='只回测名称包含该子串的策略')
    ap.add_argument('--capital', type=float, default=1000000.0, help='初始资金（默认 100 万）')
    ap.add_argument('--buy-cost-bps', type=float, default=12.5, help='买入单边成本（bp，默认12.5=0.125%%）')
    ap.add_argument('--sell-cost-bps', type=float, default=17.5, help='卖出单边成本（bp，默认17.5=0.175%%）')
    ap.add_argument('--max-weight', type=float, default=0.10,
                    help='单只股票资金上限（占总资金比例，默认 0.10；0 表示不限制）')
    args = ap.parse_args()
    if args.hold < 1:
        raise SystemExit('--hold 必须 ≥ 1')

    conn = get_mysql_connection()
    if not conn:
        raise SystemExit('数据库连接失败')
    try:
        with conn.cursor() as cur:
            signals, strat_of = load_signals(cur, args.start, args.end, args.strategy)
            if not signals:
                raise SystemExit('该条件下没有选股记录')
            dates = sorted(signals)
            codes = sorted({c for v in signals.values() for c in v})
            print('📊 信号日 %d 个（%s ~ %s），涉及股票 %d 只'
                  % (len(dates), dates[0], dates[-1], len(codes)))

            # 行情只需取到「最后一个信号日 + 90 个自然日」，覆盖持有期即可
            price_end = int((datetime.strptime(str(dates[-1]), '%Y%m%d')
                             + timedelta(days=90)).strftime('%Y%m%d'))
            cal_dates, _ = load_index_series(CALENDAR_CODE, dates[0], price_end)
            cal_dates = [int(d) for d in cal_dates if int(d) >= int(dates[0])]
            panel = load_price_panel(cur, codes, dates[0], price_end)
            # 日历并入行情里出现过的日期（数据库可能比指数 CSV 多几天）
            extra_dates = {int(d) for v in panel.values() for d in v[0]}
            calendar = sorted(set(cal_dates) | {d for d in extra_dates if d >= int(dates[0])})
            print('📅 回测日历 %d 个交易日（%s ~ %s）'
                  % (len(calendar), calendar[0], calendar[-1]))
    finally:
        close_connection(conn)

    buy_cost = args.buy_cost_bps / 10000.0
    sell_cost = args.sell_cost_bps / 10000.0
    curve, trades, stat = run_backtest(signals, strat_of, panel, calendar,
                                       args.hold, args.capital, buy_cost, sell_cost,
                                       args.max_weight)
    metrics, eq, dd = compute_metrics(curve, trades, args.capital)

    # 基准：沪深300，与净值曲线同起点
    b_dates, b_closes = load_index_series(BENCHMARK_CODE, calendar[0], calendar[-1])
    b_map = dict(zip([int(x) for x in b_dates], b_closes))
    bench_vals, last_b = [], None
    for d in eq['date']:
        last_b = b_map.get(int(d), last_b)
        bench_vals.append(last_b)
    bench_norm = None
    if bench_vals and bench_vals[0]:
        bench_norm = [(v / bench_vals[0] - 1) * 100 if v else np.nan for v in bench_vals]

    os.makedirs(OUT_DIR, exist_ok=True)
    eq_out = eq.copy()
    if bench_norm is not None:
        eq_out['benchmark_pct'] = bench_norm
    eq_out.to_csv(os.path.join(OUT_DIR, 'equity_curve.csv'), index=False, encoding='utf-8-sig')
    pd.DataFrame(trades).to_csv(os.path.join(OUT_DIR, 'trades.csv'),
                                index=False, encoding='utf-8-sig')

    srows = strategy_summary(trades)
    imgs = make_charts(eq, dd, trades, bench_norm, args.hold)
    args.period = '%s ~ %s' % (eq['date'].iloc[0], eq['date'].iloc[-1])
    extra = (
        '信号日 T 收盘后确认选股，T+1 开盘价买入（开盘涨幅≥9.5%% 视为涨停买不进，跳过 %d 笔，'
        '无开盘价/停牌跳过 %d 笔）；持有满 %d 个交易日按收盘价卖出，停牌无法成交则顺延。'
        '资金按 %d 个槽位轮动，每个信号日投入总资金/%d，当日多只信号等权分配'
        '（单只不超过总资金 %s，避免信号稀少时仓位过度集中，未用完的资金留作现金）；'
        '同一股票已有持仓时不重复买入。买卖成本分别为 %.3f%% / %.3f%%。'
        '期末未平仓 %d 笔按最后收盘价估值计入曲线，不计卖出成本。'
        '样本区间较短（策略表仅 20261113 起），结论仅作参考。'
        % (stat['skip_limit'], stat['skip_no_price'], args.hold, args.hold, args.hold,
           ('%.0f%%' % (args.max_weight * 100)) if args.max_weight > 0 else '不设上限',
           buy_cost * 100, sell_cost * 100, metrics['open_trades']))
    report_path = os.path.join(OUT_DIR, 'portfolio_backtest_report.html')
    write_report(report_path, args, metrics, srows, imgs, extra)

    print('\n' + '=' * 72)
    print('📈 回测完成：%s（%d 个交易日）' % (args.period, metrics['days']))
    print('   总收益率      : %+.2f%%' % (metrics['total_return'] * 100))
    print('   年化收益率    : %+.2f%%' % (metrics['annual_return'] * 100))
    print('   最大回撤      : %.2f%%' % (metrics['max_drawdown'] * 100))
    print('   年化波动/夏普 : %.2f%% / %.2f' % (metrics['volatility'] * 100, metrics['sharpe']))
    print('   单笔胜率/盈亏比: %.1f%% / %.2f（%d 笔，期末未平仓 %d 笔）'
          % (metrics['win_rate'] * 100, metrics['profit_factor'],
             metrics['trades'], metrics['open_trades']))
    print('   平均单笔收益  : %+.2f%%  平均持有 %.1f 日'
          % (metrics['avg_ret'], metrics['avg_hold']))
    print('   日均仓位占比  : %.1f%%（其余为现金）'
          % ((eq['position_value'] / eq['equity']).mean() * 100))
    if bench_norm is not None and bench_norm:
        print('   同期沪深300   : %+.2f%%' % bench_norm[-1])
    print('   跳过：涨停买不进 %d 笔 / 无价格 %d 笔' % (stat['skip_limit'], stat['skip_no_price']))
    if srows:
        print('   策略拆分（按平均单笔收益，前 5）：')
        for r in srows[:5]:
            print('     %-16s %4d 笔  胜率 %5.1f%%  平均 %+.2f%%'
                  % (r['strategy'], r['n'], r['win_rate'] * 100, r['avg_ret']))
    print('   输出：%s' % OUT_DIR)
    print('=' * 72)


if __name__ == '__main__':
    main()

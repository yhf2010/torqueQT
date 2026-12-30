#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""把量价形态统计结果渲染成 HTML 研究报告（内嵌图表，单文件可直接打开）。"""

import base64
import io
import json
import os

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib import rcParams

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATS_JSON = '/tmp/pv_pattern_stats.json'
OUT_HTML = os.path.join(BASE_DIR, 'stock_volume_price_pattern_report.html')

rcParams['font.sans-serif'] = ['Arial Unicode MS', 'Heiti TC', 'PingFang SC', 'Microsoft YaHei', 'SimHei']
rcParams['axes.unicode_minus'] = False

PALETTE = ['#2563eb', '#0ea5e9', '#14b8a6', '#f59e0b', '#ef4444', '#8b5cf6', '#64748b', '#22c55e']

DEFINITIONS = {
    '放量突破20日新高': '收盘价创 20 日新高 + 当日涨幅 ≥3% + 成交量 ≥20 日均量 2 倍',
    '缩量回踩后放量启动': '前 3 日均量 < 20 日均量 0.7 倍 + 当日量比 ≥1.8 + 收阳 + 站上 MA20',
    '低位放量反转': '处于 20 日区间下沿 15% 内 + 前 5 日累计跌 ≥5% + 当日涨幅 ≥3% 且量比 ≥2',
    '涨停放量': '当日涨幅 ≥9.5% + 量比 ≥1.5',
    '均线金叉放量': 'MA5 上穿 MA20 + 量比 ≥1.5 + 当日涨幅 ≥2%',
    '温和放量二连阳': '连续 2 日收阳 + 量比 1.2~2.0 + 站上 MA20（两日涨幅 <10%）',
    '高位缩量新高(对照)': '收盘创 20 日新高但量比 <0.8（量价背离，作为对照组）',
    '连跌后缩量止跌': '前 3 日连续下跌 + 当日量比 <0.7 + 收阳（超跌缩量止跌）',
}


def fig_to_base64(fig):
    buf = io.BytesIO()
    fig.savefig(buf, format='png', dpi=140, bbox_inches='tight')
    plt.close(fig)
    return base64.b64encode(buf.getvalue()).decode('ascii')


def chart_win5(stats, baseline):
    names = sorted(stats, key=lambda k: stats[k]['win5'])
    vals = [stats[k]['win5'] * 100 for k in names]
    colors = ['#ef4444' if x < baseline * 100 else '#2563eb' for x in vals]
    fig, ax = plt.subplots(figsize=(9, 4.2))
    bars = ax.barh(names, vals, color=colors, height=0.62)
    ax.axvline(baseline * 100, color='#64748b', ls='--', lw=1.2)
    ax.text(baseline * 100 + 0.15, len(names) - 0.35, '全市场基准 %.1f%%' % (baseline * 100),
            color='#475569', fontsize=9)
    for b, v in zip(bars, vals):
        ax.text(v + 0.15, b.get_y() + b.get_height() / 2, '%.1f%%' % v, va='center', fontsize=9)
    ax.set_xlabel('持有 5 个交易日上涨概率（%）')
    ax.set_title('各量价形态 T+5 上涨概率 vs 全市场基准', fontsize=12, pad=10)
    ax.set_xlim(30, max(vals) + 4)
    ax.grid(axis='x', ls=':', alpha=0.4)
    for s in ('top', 'right'):
        ax.spines[s].set_visible(False)
    return fig_to_base64(fig)


def chart_horizons(stats, baseline):
    names = sorted(stats, key=lambda k: stats[k]['win5'], reverse=True)
    x = range(len(names))
    w = 0.26
    fig, ax = plt.subplots(figsize=(10, 4))
    for i, (hold, color) in enumerate((('win3', '#93c5fd'), ('win5', '#2563eb'), ('win10', '#1e3a8a'))):
        vals = [stats[k][hold] * 100 for k in names]
        ax.bar([p + (i - 1) * w for p in x], vals, width=w, label='持有 %s 日' % hold[3:], color=color)
    ax.axhline(baseline * 100, color='#ef4444', ls='--', lw=1.1)
    ax.text(len(names) - 0.4, baseline * 100 + 0.6, '基准 %.1f%%' % (baseline * 100),
            ha='right', color='#ef4444', fontsize=9)
    ax.set_xticks(list(x))
    ax.set_xticklabels(names, rotation=18, ha='right', fontsize=9)
    ax.set_ylabel('上涨概率（%）')
    ax.set_ylim(30, 80)
    ax.set_title('不同持有周期的上涨概率对比', fontsize=12, pad=10)
    ax.legend(frameon=False, fontsize=9)
    ax.grid(axis='y', ls=':', alpha=0.4)
    for s in ('top', 'right'):
        ax.spines[s].set_visible(False)
    return fig_to_base64(fig)


def chart_yearly(yearly, baseline):
    fig, ax = plt.subplots(figsize=(9.5, 3.8))
    for i, (name, rows) in enumerate(yearly.items()):
        yrs = sorted(rows)
        vals = [rows[y]['win5'] * 100 for y in yrs]
        ax.plot(yrs, vals, marker='o', ms=4, lw=1.6, label=name, color=PALETTE[i % len(PALETTE)])
    ax.axhline(baseline * 100, color='#64748b', ls='--', lw=1.1, label='全市场基准')
    ax.set_ylabel('T+5 上涨概率（%）')
    ax.set_title('最优形态的年度稳定性（样本 ≥30 的年份）', fontsize=12, pad=10)
    ax.legend(frameon=False, fontsize=8.5, ncol=2)
    ax.grid(ls=':', alpha=0.4)
    for s in ('top', 'right'):
        ax.spines[s].set_visible(False)
    return fig_to_base64(fig)


def fmt_pct(x, signed=False):
    return ('%+.1f%%' if signed else '%.1f%%') % (x * 100)


def main():
    with open(STATS_JSON, encoding='utf-8') as f:
        data = json.load(f)
    base = data['baseline']
    stats = data['patterns']
    meta = data['meta']
    yearly = data.get('yearly', {})

    # 只保留样本量足够（≥300）的形态参与排名，避免小样本噪声
    ranked = sorted(stats.items(), key=lambda kv: kv[1]['win5'], reverse=True)
    solid = [(k, v) for k, v in ranked if v['n'] >= 300]
    best3 = solid[:3]
    worst = [kv for kv in solid if kv[1]['win5'] < base['win5'] - 0.02]

    img1 = chart_win5(stats, base['win5'])
    img2 = chart_horizons(stats, base['win5'])
    img3 = chart_yearly(yearly, base['win5']) if yearly else ''

    rows = []
    for name, st in ranked:
        d5 = (st['win5'] - base['win5']) * 100
        cls = 'pos' if d5 > 0 else 'neg'
        rows.append(
            '<tr><td class="name">%s</td><td>%s</td><td class="%s">%s</td><td>%s</td><td>%s</td>'
            '<td class="%s">%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>'
            % (name, '{:,}'.format(st['n']), cls, fmt_pct(st['win3']), fmt_pct(st['win5']),
               fmt_pct(st['win10']), cls, '%+.1fpp' % d5, fmt_pct(st['avg5'], True),
               fmt_pct(st['med5'], True), fmt_pct(st['p_gain5_5pct']), fmt_pct(st['med_mindd5'], True)))

    base_row = (
        '<tr class="base"><td class="name">全市场基准（任意一天买入）</td><td>%s</td><td>%s</td><td>%s</td>'
        '<td>%s</td><td>—</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>'
        % ('{:,}'.format(base['n']), fmt_pct(base['win3']), fmt_pct(base['win5']),
           fmt_pct(base['win10']), fmt_pct(base['avg5'], True), fmt_pct(base['med5'], True),
           fmt_pct(base['p_gain5_5pct']), fmt_pct(base['med_mindd5'], True)))

    defs = ''.join('<tr><td class="name">%s</td><td>%s</td></tr>' % (k, v) for k, v in DEFINITIONS.items()
                   if k in stats)

    # 结论要点（由数据生成，避免与表格口径不一致）
    bullets = []
    if best3:
        k, v = best3[0]
        bullets.append('**%s** 的 T+5 上涨概率最高，为 **%.1f%%**（基准 %.1f%%，超额 %+.1f 个百分点），'
                       '样本 %s 次；持有 3 日 / 10 日的胜率分别为 %.1f%% / %.1f%%。'
                       % (k, v['win5'] * 100, base['win5'] * 100, (v['win5'] - base['win5']) * 100,
                          '{:,}'.format(v['n']), v['win3'] * 100, v['win10'] * 100))
    if len(best3) > 1:
        txt = '；'.join('%s %.1f%%' % (k, v['win5'] * 100) for k, v in best3[1:])
        bullets.append('紧随其后的是 %s，均高于基准。' % txt)
    gainers = sorted(solid, key=lambda kv: kv[1]['p_gain5_5pct'], reverse=True)[:1]
    if gainers:
        k, v = gainers[0]
        bullets.append('若以「5 日内出现 5%% 以上浮盈」为目标，**%s** 的达成率最高（%.1f%%，基准 %.1f%%），'
                       '但其中位最大回撤为 %.1f%%，高弹性同时伴随较大波动。'
                       % (k, v['p_gain5_5pct'] * 100, base['p_gain5_5pct'] * 100, v['med_mindd5'] * 100))
    if worst:
        txt = '、'.join('%s（%.1f%%）' % (k, v['win5'] * 100) for k, v in worst)
        bullets.append('明显弱于基准的是 %s：这类「放量追涨」形态在 A 股全样本中胜率低于随机买入，'
                       '中位收益为负，平均收益靠少数大涨样本拉高，属高弹性低胜率类型，需严格的止损与仓位控制。' % txt)
    # 用数据说明稳定性：最优形态逐年是否稳定跑赢基准
    top_name, top_st = best3[0] if best3 else ('', {})
    if top_name in yearly and yearly[top_name]:
        yrs = yearly[top_name]
        below = [y for y, v in yrs.items() if v['win5'] < base['win5']]
        lo = min(yrs.items(), key=lambda kv: kv[1]['win5'])
        hi = max(yrs.items(), key=lambda kv: kv[1]['win5'])
        bullets.append('稳定性提示：%s 在 %d 个年份中有 %d 年低于基准（最差 %s 年 %.1f%%），'
                       '最好是 %s 年 %.1f%%，收益高度依赖随后是否出现普涨反弹，不能当作稳定套利信号。'
                       % (top_name, len(yrs), len(below), lo[0], lo[1]['win5'] * 100,
                          hi[0], hi[1]['win5'] * 100))
    if '涨停放量' in stats and '放量突破20日新高' in stats:
        bullets.append('统计口径下「涨停放量」「放量突破20日新高」T+5 中位收益分别为 %.2f%% / %.2f%%，'
                       '但 5 日内出现 5%% 以上浮盈的概率达 %.1f%% / %.1f%%（基准 %.1f%%）：'
                       '波动大、少数样本贡献主要涨幅，适合短线快进快出而非买入持有。'
                       % (stats['涨停放量']['med5'] * 100, stats['放量突破20日新高']['med5'] * 100,
                          stats['涨停放量']['p_gain5_5pct'] * 100,
                          stats['放量突破20日新高']['p_gain5_5pct'] * 100,
                          base['p_gain5_5pct'] * 100))

    _tpl = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>股票量价形态研究报告（2016-2026）</title>
<style>
:root{--ink:#0f172a;--sub:#475569;--line:#e2e8f0;--blue:#2563eb;--bg:#f8fafc}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.7 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif}
.wrap{max-width:1120px;margin:0 auto;padding:32px 24px 64px}
h1{font-size:26px;margin:0 0 6px}
.sub{color:var(--sub);margin-bottom:22px}
.grid{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:18px 0 26px}
.card{background:#fff;border:1px solid var(--line);border-radius:12px;padding:14px 16px}
.card .k{color:var(--sub);font-size:12px}
.card .v{font-size:20px;font-weight:600;margin-top:2px}
h2{font-size:17px;margin:34px 0 12px;padding-left:10px;border-left:4px solid var(--blue)}
ul{padding-left:20px;margin:8px 0}
li{margin:6px 0}
table{width:100%;border-collapse:collapse;background:#fff;border:1px solid var(--line);border-radius:12px;overflow:hidden;font-size:13px}
th,td{padding:9px 10px;text-align:right;border-bottom:1px solid var(--line);white-space:nowrap}
th{background:#f1f5f9;color:var(--sub);font-weight:600;text-align:right}
th:first-child,td:first-child,td.name{text-align:left}
td.name{font-weight:600;white-space:normal;min-width:150px}
td.pos{color:#dc2626}
td.neg{color:#16a34a}
tr.base td{background:#fefce8;font-weight:600}
figure{margin:18px 0;background:#fff;border:1px solid var(--line);border-radius:12px;padding:10px}
img{width:100%;display:block}
.note{background:#fff;border:1px solid var(--line);border-left:4px solid #f59e0b;border-radius:10px;padding:12px 16px;color:var(--sub)}
.note b{color:var(--ink)}
code{background:#eef2ff;padding:1px 5px;border-radius:4px;font-size:12px}
</style>
</head>
<body><div class="wrap">
<h1>股票量价形态研究报告</h1>
<div class="sub">数据区间 {d0} - {d1} ｜ 全市场 {stocks} 只股票 ｜ {rows} 条日线记录 ｜ 8 种量价形态 × 3 个持有周期</div>

<div class="grid">
  <div class="card"><div class="k">统计样本（可买入且满 10 日）</div><div class="v">{base_n}</div></div>
  <div class="card"><div class="k">基准上涨概率（T+5）</div><div class="v">{base_win5}</div></div>
  <div class="card"><div class="k">基准平均收益（T+5）</div><div class="v">{base_avg5}</div></div>
  <div class="card"><div class="k">最优形态（T+5）</div><div class="v">{best_name}</div></div>
</div>

<h2>核心结论</h2>
<ul>{bullets}</ul>

<h2>统计口径</h2>
<div class="note">
<b>信号日 T 收盘后识别形态 → T+1 开盘价买入 → 持有 3 / 5 / 10 个交易日后按收盘价卖出。</b>
次日开盘价高于前收盘 9.5% 视为「一字/跳空涨停买不进」，样本剔除；
收益未扣交易成本与滑点；同一股票相邻交易日的形态会重叠，样本并非完全独立。
「涨幅」以不复权收盘价计算，<code>stock_history_data</code> 中的价格为 tushare 原始未复权价——
除权除息日会出现非交易性跳空，可能让「前期跌幅 / 创新低」类条件出现误判（高送转除权日尤甚），
实盘复核建议换用前复权数据。
</div>

<h2>各形态表现（按 T+5 上涨概率排序）</h2>
<table>
<thead><tr><th>量价形态</th><th>样本数</th><th>T+3 胜率</th><th>T+5 胜率</th><th>T+10 胜率</th><th>T+5 超额</th><th>T+5 均收益</th><th>T+5 中位收益</th><th>5日内浮盈≥5%概率</th><th>5日内最大回撤(中位)</th></tr></thead>
<tbody>
{table_rows}
{base_row}
</tbody></table>

<figure><img src="data:image/png;base64,{img1}" alt="T+5 上涨概率对比"></figure>
<figure><img src="data:image/png;base64,{img2}" alt="不同持有周期对比"></figure>
<figure><img src="data:image/png;base64,{img3}" alt="年度稳定性"></figure>

<h2>形态定义</h2>
<table><thead><tr><th>形态</th><th>触发条件（T 日收盘可判定）</th></tr></thead><tbody>{defs}</tbody></table>

<h2>使用建议</h2>
<ul>
<li>优先按「胜率 × 均收益」双高的形态选股：胜率高于基准但平均收益为负的形态，说明小赚大亏，需配合止损。</li>
<li>形态只是筛选入口，实盘还要叠加流动性（成交额）、市值与行业分散；本统计未做市值分层。</li>
<li>「涨停放量」「低位放量反转」这类高弹性形态波动更大，适合小仓位、快进快出；「缩量回踩后放量启动」「均线金叉放量」更适合波段持有。</li>
<li>弱市年份（2016 / 2018 / 2022）整体胜率会同步下移，形态优势随之收窄，建议结合大盘环境控制仓位。</li>
</ul>
</div></body></html>"""
    # CSS 里的 {} 需要转义，正文里的 {字段} 才是占位符
    _head, _body = _tpl.split('<body>', 1)
    html = (_head.replace('{', '{{').replace('}', '}}') + '<body>' + _body).format(
        d0=str(meta['date_range'][0]), d1=str(meta['date_range'][1]),
        stocks='{:,}'.format(meta['stocks']), rows='{:,}'.format(meta['rows']),
        base_n='{:,}'.format(base['n']), base_win5=fmt_pct(base['win5']),
        base_avg5=fmt_pct(base['avg5'], True),
        best_name=best3[0][0] if best3 else '—',
        bullets=''.join('<li>%s</li>' % b.replace('**', '') for b in bullets),
        base_row=base_row, defs=defs, table_rows='\n'.join(rows),
        img1=img1, img2=img2, img3=img3 or img1)

    with open(OUT_HTML, 'w', encoding='utf-8') as f:
        f.write(html)
    print('报告已生成:', OUT_HTML)


if __name__ == '__main__':
    main()

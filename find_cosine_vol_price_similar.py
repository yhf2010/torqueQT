#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
选股策略: 余弦量价特征相似选股
================================================================
按目标股票在指定区间内的量价特征（放量/上涨 四状态布尔特征），
用余弦相似度检索全市场走势最接近的股票。

计算口径全部由 module_cosine_vol_price_similar.py 提供：
  state = is_volume_surge * 2 + is_up
  S = w1·状态一致率 + w2·放量余弦 + w3·上涨余弦       默认 0.50 / 0.25 / 0.25
  最终相似度 = S × 0.6 + MA30角度相似度 × 0.4
      MA30 角度 = 区间两端 MA30 连线与横轴夹角 atan(日均涨跌幅%)（与 K线图「+测斜率」同口径）
      角度相似度 = exp(−|目标z − 候选z| / 2)，z 为同批样本内 MA30 角度的截面标准分
  结构惩罚（最近一个交易日，可叠加，每条 -5%）：
      目标 MA5>MA30 而候选 MA5<MA30；目标 close>MA30 而候选 close<MA30

参数：
  target      目标股票：688213.SH / 688213 / 思特威
  start/end   开始/结束日期（YYYYMMDD 或 YYYY-MM-DD），缺省为最近 30 个交易日
  threshold   相似度阈值，默认 0.75

输出：
  目标股票固定在第一行（相似度 1.0），其后为相似度 ≥ 阈值的股票，
  按相似度降序，含股票名称、代码、相似度、行业分类。

用法：
  python3 find_cosine_vol_price_similar.py -t 688213.SH
  python3 find_cosine_vol_price_similar.py -t 思特威 -s 20261103 -e 20261211 --threshold 0.90

作为模块调用：
  from find_cosine_vol_price_similar import find_cosine_vol_price_similar
  rows, ctx = find_cosine_vol_price_similar('688213.SH', '20261103', '20261211', 0.75)
"""

import argparse
import os
import sys

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
import module_cosine_vol_price_similar as cvps
import module_similarity_score_adjust as msa
from module_insert_strategy_selected_record import record_selected_stocks

STRATEGY_NAME = '余弦量价特征相似选股'
DEFAULT_WINDOW_DAYS = 30      # 默认取最近 30 个交易日
DEFAULT_THRESHOLD = 0.75      # 默认相似度阈值


def recent_trade_dates(days=DEFAULT_WINDOW_DAYS):
    """量价特征表最近 days 个交易日 -> (最早, 最新)，YYYYMMDD。"""
    conn = cvps.get_conn(dict_cursor=True)
    try:
        cur = conn.cursor()
        cur.execute("SELECT DISTINCT trade_date FROM stock_vol_price_feature_t "
                    "ORDER BY trade_date DESC LIMIT %s", (int(days),))
        rows = cur.fetchall()
    finally:
        conn.close()
    if not rows:
        raise RuntimeError('量价特征表 stock_vol_price_feature_t 无数据')
    dates = sorted(str(r['trade_date']) for r in rows)
    return dates[0], dates[-1]


def find_cosine_vol_price_similar(target, start=None, end=None,
                                  threshold=DEFAULT_THRESHOLD,
                                  window_days=DEFAULT_WINDOW_DAYS):
    """计算目标股票与全市场的量价特征余弦相似度。

    返回 (rows, ctx)：
      rows —— 首行为目标股票（相似度 1.0），其后为相似度 ≥ threshold 的股票，按相似度降序；
              每条含 ts_code / stock_name / industry / score / is_template
      ctx  —— 计算上下文（目标股票、区间、交易日数、样本数等）
    """
    target = (target or '').strip()
    if not target:
        raise ValueError('缺少目标股票代码或名称')
    if not start or not end:
        d_start, d_end = recent_trade_dates(window_days)
        start = start or d_start
        end = end or d_end
    start, end = cvps.norm_date(start), cvps.norm_date(end)
    if start > end:
        raise ValueError(f'开始日期 {start} 晚于结束日期 {end}')
    threshold = float(threshold)
    if not (0 < threshold <= 1):
        raise ValueError('相似度阈值需在 0~1 之间')

    # top_n 取全市场，阈值过滤在下方完成
    sim, ctx = cvps.find_similar_cosine(target, start, end, top_n=10 ** 9)

    # 结构惩罚：目标与候选最近交易日多空结构不一致时扣分（每条规则 -5%）
    penalty_map = msa.structure_penalty_map(
        ctx['ts_code'], sim['ts_code'].tolist(), ctx['end'])
    if penalty_map:
        sim['trend_penalty'] = sim['ts_code'].map(penalty_map).fillna(0.0)
        sim['s_total'] = sim['s_total'] * (1 - sim['trend_penalty'])
        sim = sim.sort_values(['s_total', 'cos_comp', 'agree'],
                              ascending=False).reset_index(drop=True)

    rows = [{
        'ts_code': ctx['ts_code'],
        'stock_name': ctx['name'],
        'industry': ctx['industry'],
        'score': 1.0,
        'is_template': True,
    }]
    for _, r in sim.iterrows():
        score = float(r['s_total'])
        if score < threshold:
            continue
        rows.append({
            'ts_code': r['ts_code'],
            'stock_name': r['stock_name'],
            'industry': r['industry'],
            'score': round(score, 4),
            'is_template': False,
        })

    ctx = dict(ctx, start=start, end=end, threshold=threshold,
               hit_count=len(rows) - 1)
    return rows, ctx


def main():
    parser = argparse.ArgumentParser(
        description='量价特征余弦高相似选股（模板区间 vs 全市场）')
    parser.add_argument('target_pos', nargs='?', default=None,
                        help='目标股票代码或名称（等价于 -t）')
    parser.add_argument('-t', '--target', default=None,
                        help='目标股票：688213.SH / 688213 / 思特威')
    parser.add_argument('-s', '--start', default=None,
                        help=f'开始日期，缺省为最近 {DEFAULT_WINDOW_DAYS} 个交易日的最早一天')
    parser.add_argument('-e', '--end', default=None,
                        help=f'结束日期，缺省为最近交易日')
    parser.add_argument('--threshold', type=float, default=DEFAULT_THRESHOLD,
                        help=f'相似度阈值，默认 {DEFAULT_THRESHOLD}')
    args = parser.parse_args()

    target = (args.target or args.target_pos or '').strip()
    if not target:
        print('❌ 缺少目标股票代码或名称（-t/--target）', file=sys.stderr)
        return 1

    print('=' * 80)
    print(f'🔍 {STRATEGY_NAME}（目标股票 vs 全市场）')
    print(f'  目标股票: {target}')
    print(f'  相似度阈值: {args.threshold}')
    print('=' * 80)

    try:
        rows, ctx = find_cosine_vol_price_similar(
            target, args.start, args.end, args.threshold)
    except Exception as exc:
        print(f'❌ 计算失败：{exc}', file=sys.stderr)
        return 1

    print(f'  目标股票: {ctx["ts_code"]} {ctx["name"]}')
    print(f'  日期区间: {ctx["start"]} ~ {ctx["end"]}'
          f'（{ctx["n_dates"]} 个交易日，样本 {ctx["n_universe"]} 只）')
    print(f'  相似度阈值: {ctx["threshold"]:.2f}，命中 {ctx["hit_count"]} 只（不含目标股票）')

    print(f'\n🔥 相似度排名（阈值 {ctx["threshold"]:.2f}，目标股票置顶）：')
    for i, r in enumerate(rows, 1):
        tag = ' [目标]' if r['is_template'] else ''
        print(f'{i:>2}. {r["ts_code"]:<11} {r["stock_name"]:<9} '
              f'行业={r["industry"]} 相似度={r["score"]:.4f}{tag}')
    if not ctx['hit_count']:
        print(f'   （没有股票达到相似度阈值 {ctx["threshold"]:.2f}，可下调阈值或延长区间）')

    # 选股结果入库（便于回测）：仅记录相似股票，目标股票本身不计入
    hits = [{'ts_code': r['ts_code'], 'stock_name': r['stock_name'],
             'selected': 1, 'similarity': r['score'],
             'template_stock_name': ctx['name']}
            for r in rows if not r['is_template']]
    record_selected_stocks(STRATEGY_NAME, hits, ctx['end'])
    if hits:
        print(f'✅ 选股结果已入库：{len(hits)} 只（日期 {ctx["end"]}）')

    print(f'\n🎉 {STRATEGY_NAME}完成：目标股票 1 只 + 相似股票 {ctx["hit_count"]} 只')
    return 0


if __name__ == '__main__':
    sys.exit(main())
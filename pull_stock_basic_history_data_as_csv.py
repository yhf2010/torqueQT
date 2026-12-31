#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
获取股票每日市值/换手率，逐月导出为 CSV，供历史回测与模型训练使用。

数据来源：tushare pro `daily_basic` 接口，按交易日批量拉取全市场（每交易日 1 次调用）。
时间范围：20160105 ~ 20261228（默认，可用 --start / --end 覆盖）。
输出：stock_history_data/basic_data_train_{yyyyMM}.csv，每月一个文件，
      列固定为：股票代码 日期 总市值 流通市值 换手率 换手率_自由流通
      （日期为 YYYYMMDD；市值单位「万元」、换手率单位「%」，均为 tushare 原始口径）

用途：backtest_scanner 依赖 total_mv / circ_mv 做市值过滤的选股策略
      （底部反弹选股、2浪日线选股等），历史区间缺少本文件时这些策略选不出股票。

断点续跑：已存在且非空的月份文件默认跳过，加 --overwrite 强制重新生成。

用法:
    python pull_stock_basic_history_data_as_csv.py                    # 拉取 20160105~20261228 全量
    python pull_stock_basic_history_data_as_csv.py --overwrite        # 全部重新生成
    python pull_stock_basic_history_data_as_csv.py --start 20261201 --end 20261228   # 只跑指定区间
"""

import argparse
import os
import time

import pandas as pd
import tushare as ts

pro = ts.pro_api('228556619d635e28811329f4ecf6c70ae9ab57cc7a4e4d9b3b540ff3')

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
OUTPUT_DIR = os.path.join(BASE_DIR, 'stock_history_data')

DEFAULT_START_DATE = '20160105'
DEFAULT_END_DATE = '20261228'

# daily_basic 接口返回字段（只取回测需要的 5 列）
BASIC_FIELDS = 'ts_code,trade_date,total_mv,circ_mv,turnover_rate,turnover_rate_f'

# 输出列名（顺序即 CSV 列顺序）
OUTPUT_COLUMNS = ['股票代码', '日期', '总市值', '流通市值', '换手率', '换手率_自由流通']

# 接口限流：与 pull_stock_history_data_as_csv.py 保持一致，0.15 秒间隔可稳定在限额内
CALL_INTERVAL_SECONDS = 0.15
MAX_RETRY_TIMES = 3


def get_trade_dates(start_date, end_date):
    """从交易日历取区间内全部开市日（升序）。

    :param start_date: 起始日期 YYYYMMDD
    :param end_date: 结束日期 YYYYMMDD
    :return: ['YYYYMMDD', ...]
    """
    cal = pro.trade_cal(exchange='SSE', start_date=start_date, end_date=end_date, is_open='1')
    if cal is None or cal.empty:
        return []
    return sorted(cal['cal_date'].astype(str).tolist())


def fetch_daily_basic(trade_date):
    """拉取指定交易日全市场市值数据，失败自动重试（含限流等待）。"""
    last_err = None
    for attempt in range(1, MAX_RETRY_TIMES + 1):
        try:
            df = pro.daily_basic(trade_date=trade_date, fields=BASIC_FIELDS)
            return df if df is not None else pd.DataFrame()
        except Exception as exc:  # 网络抖动 / 限流 / 服务端 5xx
            last_err = exc
            msg = str(exc)
            wait = 20 if '每分钟' in msg or 'limit' in msg.lower() else 3
            print('  ⚠️ %s 拉取失败（第 %d/%d 次）：%s，%d 秒后重试'
                  % (trade_date, attempt, MAX_RETRY_TIMES, msg, wait))
            time.sleep(wait)
    raise RuntimeError('交易日 %s 拉取失败：%s' % (trade_date, last_err))


def to_output_frame(frames):
    """把多个交易日的原始 DataFrame 合并成输出格式（中文列名、按日期+代码排序）。"""
    if not frames:
        return pd.DataFrame(columns=OUTPUT_COLUMNS)
    df = pd.concat(frames, ignore_index=True)
    out = pd.DataFrame({
        '股票代码': df['ts_code'],
        '日期': df['trade_date'],
        '总市值': df['total_mv'],
        '流通市值': df['circ_mv'],
        '换手率': df['turnover_rate'],
        '换手率_自由流通': df['turnover_rate_f'],
    })
    return out.sort_values(['日期', '股票代码'], kind='mergesort').reset_index(drop=True)


def month_file_path(month):
    """某月份（yyyyMM）对应的输出文件路径。"""
    return os.path.join(OUTPUT_DIR, 'basic_data_train_%s.csv' % month)


def main():
    parser = argparse.ArgumentParser(description='按月导出股票市值/换手率供历史回测使用')
    parser.add_argument('--start', default=DEFAULT_START_DATE, help='起始日期 YYYYMMDD')
    parser.add_argument('--end', default=DEFAULT_END_DATE, help='结束日期 YYYYMMDD')
    parser.add_argument('--overwrite', action='store_true', help='已存在的月份文件重新生成')
    args = parser.parse_args()

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    print('📊 数据区间: %s ~ %s' % (args.start, args.end))
    print('📁 输出目录: %s' % OUTPUT_DIR)

    trade_dates = get_trade_dates(args.start, args.end)
    if not trade_dates:
        print('❌ 区间内没有交易日，请检查 --start / --end')
        return 1
    print('📅 区间内交易日: %d 天' % len(trade_dates))

    months = {}
    for d in trade_dates:
        months.setdefault(d[:6], []).append(d)

    total_days = 0
    skipped_months = 0
    started_at = time.time()

    for idx, month in enumerate(sorted(months), 1):
        dates = months[month]
        path = month_file_path(month)
        if not args.overwrite and os.path.isfile(path) and os.path.getsize(path) > 0:
            skipped_months += 1
            print('[%d/%d] ⏭️ %s 已存在，跳过（%d 个交易日）'
                  % (idx, len(months), os.path.basename(path), len(dates)))
            continue

        frames = []
        for trade_date in dates:
            df = fetch_daily_basic(trade_date)
            if df.empty:
                print('  ⚠️ %s 无数据' % trade_date)
            else:
                frames.append(df)
            total_days += 1
            time.sleep(CALL_INTERVAL_SECONDS)

        out = to_output_frame(frames)
        out.to_csv(path, index=False, encoding='utf-8-sig')
        print('[%d/%d] ✅ %s 已生成：%d 行（%d 个交易日）'
              % (idx, len(months), os.path.basename(path), len(out), len(dates)))

    elapsed = time.time() - started_at
    print('🎉 完成：共 %d 个月文件，跳过 %d 个已存在月份，拉取 %d 个交易日，耗时 %.1f 秒'
          % (len(months), skipped_months, total_days, elapsed))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

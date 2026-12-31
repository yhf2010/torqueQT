#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
获取股票日交易数据并逐月导出为 CSV，供模型训练使用。

数据来源：tushare pro `daily` 接口，按交易日批量拉取全市场（每交易日 1 次调用）。
时间范围：20160105 ~ 20261228（默认，可用 --start / --end 覆盖）。
输出：stock_history_data/stock_data_train_{yyyyMM}.csv，每月一个文件，
      列固定为：股票代码 日期 开盘价 收盘价 最高价 最低价 成交量 成交额
      （日期为 YYYYMMDD；成交量单位「手」，成交额单位「千元」，均为 tushare 原始口径）

断点续跑：已存在且非空的月份文件默认跳过，加 --overwrite 强制重新生成。

用法:
    python pull_stock_history_data_as_csv.py                    # 拉取 20160105~20261228 全量
    python pull_stock_history_data_as_csv.py --overwrite        # 全部重新生成
    python pull_stock_history_data_as_csv.py --start 20261201 --end 20261228   # 只跑指定区间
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

# daily 接口返回字段（只取训练需要的 8 列）
DAILY_FIELDS = 'ts_code,trade_date,open,close,high,low,vol,amount'

# 输出列名（顺序即 CSV 列顺序）
OUTPUT_COLUMNS = ['股票代码', '日期', '开盘价', '收盘价', '最高价', '最低价', '成交量', '成交额']

# 接口限流：daily 每分钟最多 500 次，单次调用后间隔 0.15 秒可稳定保持在限额内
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


def fetch_daily(trade_date):
    """拉取指定交易日全市场日线，失败自动重试（含限流等待）。"""
    last_err = None
    for attempt in range(1, MAX_RETRY_TIMES + 1):
        try:
            df = pro.daily(trade_date=trade_date, fields=DAILY_FIELDS)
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
        '开盘价': df['open'],
        '收盘价': df['close'],
        '最高价': df['high'],
        '最低价': df['low'],
        '成交量': df['vol'],
        '成交额': df['amount'],
    })
    return out.sort_values(['日期', '股票代码'], kind='mergesort').reset_index(drop=True)


def month_file_path(month):
    """某月份（yyyyMM）对应的输出文件路径。"""
    return os.path.join(OUTPUT_DIR, 'stock_data_train_%s.csv' % month)


def main():
    parser = argparse.ArgumentParser(description='按月导出股票日交易数据供模型训练')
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

    # 按月份分组，逐月处理：一个月的数据量约 20 个交易日 × 5000 只股票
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
            df = fetch_daily(trade_date)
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

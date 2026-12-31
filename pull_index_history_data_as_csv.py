#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
获取主要指数日交易数据并逐月导出为 CSV，供模型训练使用。

数据来源：tushare pro `index_daily` 接口（每个指数 1 次调用覆盖整段区间）。
时间范围：20160105 ~ 20261228（默认，可用 --start / --end 覆盖）。
输出：stock_history_data/index_data_train_{yyyyMM}.csv（与个股训练数据同目录、不同前缀），
      列固定为：指数代码 日期 开盘价 收盘价 最高价 最低价 成交量 成交额
      （日期为 YYYYMMDD；成交量单位「手」、成交额单位「千元」，均为 tushare 原始口径）

断点续跑：已存在且非空的月份文件默认跳过，加 --overwrite 强制重新生成。

用法:
    python pull_index_history_data_as_csv.py                    # 拉取 20160105~20261228 全量
    python pull_index_history_data_as_csv.py --overwrite        # 全部重新生成
    python pull_index_history_data_as_csv.py --start 20261201 --end 20261228   # 只跑指定区间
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

# 主要指数：项目核心指数（上证/科创50/创业板/中证全指）+ 常用宽基
INDEX_CODES = [
    ('000001.SH', '上证指数'),
    ('399001.SZ', '深证成指'),
    ('399006.SZ', '创业板指'),
    ('000688.SH', '科创50'),
    ('000016.SH', '上证50'),
    ('000300.SH', '沪深300'),
    ('000905.SH', '中证500'),
    ('000852.SH', '中证1000'),
    ('000985.CSI', '中证全指'),
]

# index_daily 接口返回字段（只取训练需要的 7 列）
INDEX_FIELDS = 'ts_code,trade_date,open,close,high,low,vol,amount'

# 输出列名（顺序即 CSV 列顺序）
OUTPUT_COLUMNS = ['指数代码', '日期', '开盘价', '收盘价', '最高价', '最低价', '成交量', '成交额']

CALL_INTERVAL_SECONDS = 0.2
MAX_RETRY_TIMES = 3


def fetch_index_daily(ts_code, start_date, end_date):
    """拉取单个指数区间日线，失败自动重试（含限流等待）。"""
    last_err = None
    for attempt in range(1, MAX_RETRY_TIMES + 1):
        try:
            df = pro.index_daily(ts_code=ts_code, start_date=start_date,
                                 end_date=end_date, fields=INDEX_FIELDS)
            return df if df is not None else pd.DataFrame()
        except Exception as exc:  # 网络抖动 / 限流 / 服务端 5xx
            last_err = exc
            msg = str(exc)
            wait = 20 if '每分钟' in msg or 'limit' in msg.lower() else 3
            print('  ⚠️ %s 拉取失败（第 %d/%d 次）：%s，%d 秒后重试'
                  % (ts_code, attempt, MAX_RETRY_TIMES, msg, wait))
            time.sleep(wait)
    raise RuntimeError('指数 %s 拉取失败：%s' % (ts_code, last_err))


def to_output_frame(frames):
    """把各指数原始 DataFrame 合并成输出格式（中文列名、按日期+代码排序）。"""
    if not frames:
        return pd.DataFrame(columns=OUTPUT_COLUMNS)
    df = pd.concat(frames, ignore_index=True)
    out = pd.DataFrame({
        '指数代码': df['ts_code'],
        '日期': df['trade_date'],
        '开盘价': df['open'],
        '收盘价': df['close'],
        '最高价': df['high'],
        '最低价': df['low'],
        '成交量': df['vol'],
        '成交额': df['amount'],
    })
    return out.sort_values(['日期', '指数代码'], kind='mergesort').reset_index(drop=True)


def month_file_path(month):
    return os.path.join(OUTPUT_DIR, 'index_data_train_%s.csv' % month)


def main():
    parser = argparse.ArgumentParser(description='按月导出主要指数日交易数据供模型训练')
    parser.add_argument('--start', default=DEFAULT_START_DATE, help='起始日期 YYYYMMDD')
    parser.add_argument('--end', default=DEFAULT_END_DATE, help='结束日期 YYYYMMDD')
    parser.add_argument('--overwrite', action='store_true', help='已存在的月份文件重新生成')
    args = parser.parse_args()

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    print('📊 数据区间: %s ~ %s' % (args.start, args.end))
    print('📁 输出目录: %s（前缀 index_data_train_）' % OUTPUT_DIR)
    print('📈 指数数量: %d 个' % len(INDEX_CODES))

    frames = []
    for code, name in INDEX_CODES:
        df = fetch_index_daily(code, args.start, args.end)
        if df.empty:
            print('  ⚠️ %s（%s）区间内无数据' % (code, name))
        else:
            frames.append(df)
            print('  ✅ %s（%s）%d 行 %s~%s'
                  % (code, name, len(df), df['trade_date'].min(), df['trade_date'].max()))
        time.sleep(CALL_INTERVAL_SECONDS)

    if not frames:
        print('❌ 未获取到任何指数数据')
        return 1

    out = to_output_frame(frames)
    out['月'] = out['日期'].astype(str).str[:6]

    written = skipped = 0
    for month, part in out.groupby('月'):
        path = month_file_path(month)
        if not args.overwrite and os.path.isfile(path) and os.path.getsize(path) > 0:
            skipped += 1
            continue
        part.drop(columns=['月']).to_csv(path, index=False, encoding='utf-8-sig')
        written += 1

    print('🎉 完成：共 %d 个月，新写入 %d 个文件，跳过 %d 个已存在月份，合计 %d 行'
          % (out['月'].nunique(), written, skipped, len(out)))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

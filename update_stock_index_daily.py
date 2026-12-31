#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os
import sys
import pandas as pd
import numpy as np
from datetime import datetime

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from module_mysql_connection import get_mysql_connection, close_connection

import tushare as ts

# 股指常量：ts_code -> 股指名称（原 股指代码/stock_index.csv 内容硬编码）
STOCK_INDEXES = {
    '000001.SH':  '上证指数',
    '000300.SH':  '沪深300',
    '000905.SH':  '中证500',
    '000852.SH':  '中证1000',
    '000985.CSI': '中证全指',
}

def get_stock_index_codes():
    """直接返回常量中的股指代码列表（保持原有顺序）。"""
    codes = list(STOCK_INDEXES.keys())
    print(f"✅ 加载 {len(codes)} 个股指代码")
    return codes

def create_table(connection):
    create_sql = """
    CREATE TABLE IF NOT EXISTS stock_index_daily_t (
        ts_code VARCHAR(20) NOT NULL,
        trade_date VARCHAR(8) NOT NULL,
        close FLOAT,
        open FLOAT,
        high FLOAT,
        low FLOAT,
        pre_close FLOAT,
        `change` FLOAT,
        pct_chg FLOAT,
        vol FLOAT,
        amount FLOAT,
        update_time TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',
        PRIMARY KEY (ts_code, trade_date)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """
    
    try:
        with connection.cursor() as cursor:
            cursor.execute(create_sql)
        connection.commit()
        print("✅ 表结构创建成功")
        return True
    except Exception as e:
        print(f"❌ 创建表失败: {e}")
        return False

def truncate_table(connection):
    truncate_sql = "TRUNCATE TABLE stock_index_daily_t"
    
    try:
        with connection.cursor() as cursor:
            cursor.execute(truncate_sql)
        connection.commit()
        print("✅ 表数据已清空")
        return True
    except Exception as e:
        print(f"❌ 清空表失败: {e}")
        return False

def fetch_index_data(codes):
    all_data = []
    pro = ts.pro_api('228556619d635e28811329f4ecf6c70ae9ab57cc7a4e4d9b3b540ff3')
    
    for code in codes:
        name = STOCK_INDEXES.get(code, '')
        print(f"🔄 正在获取 {code} {name} 的数据...")
        try:
            df = pro.index_daily(ts_code=code)
            if df is not None and not df.empty:
                df = df.fillna(0)
                all_data.append(df)
                print(f"✅ 获取 {code} {name} 数据成功，共 {len(df)} 条")
            else:
                print(f"⚠️ {code} {name} 没有数据")
        except Exception as e:
            print(f"❌ 获取 {code} {name} 数据失败: {e}")
    
    if all_data:
        result = pd.concat(all_data, ignore_index=True)
        result = result.fillna(0)
        return result
    return None

def safe_value(v):
    if pd.isna(v) or (isinstance(v, float) and np.isnan(v)):
        return None
    return v

def insert_data(connection, df):
    insert_sql = """
    INSERT INTO stock_index_daily_t (
        ts_code, trade_date, close, open, high, low, pre_close, `change`, pct_chg, vol, amount
    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
    ON DUPLICATE KEY UPDATE
        close=VALUES(close),
        open=VALUES(open),
        high=VALUES(high),
        low=VALUES(low),
        pre_close=VALUES(pre_close),
        `change`=VALUES(`change`),
        pct_chg=VALUES(pct_chg),
        vol=VALUES(vol),
        amount=VALUES(amount)
    """
    
    try:
        with connection.cursor() as cursor:
            for _, row in df.iterrows():
                cursor.execute(insert_sql, (
                    safe_value(row['ts_code']),
                    safe_value(row['trade_date']),
                    safe_value(row['close']),
                    safe_value(row['open']),
                    safe_value(row['high']),
                    safe_value(row['low']),
                    safe_value(row['pre_close']),
                    safe_value(row['change']),
                    safe_value(row['pct_chg']),
                    safe_value(row['vol']),
                    safe_value(row['amount'])
                ))
        connection.commit()
        print(f"✅ 成功插入 {len(df)} 条数据")
        return True
    except Exception as e:
        print(f"❌ 插入数据失败: {e}")
        return False

def main():
    print("=" * 80)
    print("股指日数据更新")
    print("=" * 80)
    
    codes = get_stock_index_codes()
    if not codes:
        print("❌ 没有获取到股指代码，退出程序")
        return 1
    
    connection = get_mysql_connection()
    if not connection:
        print("❌ 数据库连接失败，退出程序")
        return 1
    
    try:
        if not create_table(connection):
            return 1
        
        # 先拉取、后清表：拉取失败时保留原有历史数据，避免回补把指数行情清空
        df = fetch_index_data(codes)
        if df is None or df.empty:
            print("❌ 没有获取到任何数据（已保留原有数据）")
            return 1
        
        if not truncate_table(connection):
            return 1
        
        if not insert_data(connection, df):
            return 1
        
    finally:
        close_connection(connection)
    
    print("\n" + "=" * 80)
    print("🎉 股指日数据更新完成!")
    print("=" * 80)
    return 0

if __name__ == "__main__":
    sys.exit(main() or 0)
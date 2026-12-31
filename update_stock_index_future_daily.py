#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os
import sys
import pandas as pd
from datetime import datetime

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from module_mysql_connection import get_mysql_connection, close_connection

import tushare as ts

# 股指期货合约常量：ts_code -> 合约含义（原 股指期货代码/stock_index_future.csv 内容硬编码）
STOCK_INDEX_FUTURES = {
    'IML.CFX': '中证1000',
    'ICL.CFX': '中证500',
    'IHL.CFX': '上证',
    'IFL.CFX': '沪深300',
}

def get_stock_index_codes():
    """直接返回常量中的股指期货合约代码列表（保持原有顺序）。"""
    codes = list(STOCK_INDEX_FUTURES.keys())
    print(f"✅ 加载 {len(codes)} 个股指合约代码")
    return codes

def create_table(connection):
    create_sql = """
    CREATE TABLE IF NOT EXISTS stock_index_future_daily_t (
        ts_code VARCHAR(20) NOT NULL,
        trade_date VARCHAR(8) NOT NULL,
        pre_close FLOAT,
        pre_settle FLOAT,
        open FLOAT,
        high FLOAT,
        low FLOAT,
        close FLOAT,
        settle FLOAT,
        vol FLOAT,
        amount FLOAT,
        oi FLOAT,
        oi_chg FLOAT,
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
    truncate_sql = "TRUNCATE TABLE stock_index_future_daily_t"
    
    try:
        with connection.cursor() as cursor:
            cursor.execute(truncate_sql)
        connection.commit()
        print("✅ 表数据已清空")
        return True
    except Exception as e:
        print(f"❌ 清空表失败: {e}")
        return False

def fetch_future_data(codes):
    all_data = []
    pro = ts.pro_api('228556619d635e28811329f4ecf6c70ae9ab57cc7a4e4d9b3b540ff3')
    
    for code in codes:
        print(f"🔄 正在获取 {code} 的数据...")
        try:
            df = pro.fut_daily(ts_code=code, start_date='', end_date='')
            if df is not None and not df.empty:
                all_data.append(df)
                print(f"✅ 获取 {code} 数据成功，共 {len(df)} 条")
            else:
                print(f"⚠️ {code} 没有数据")
        except Exception as e:
            print(f"❌ 获取 {code} 数据失败: {e}")
    
    if all_data:
        return pd.concat(all_data, ignore_index=True)
    return None

def insert_data(connection, df):
    insert_sql = """
    INSERT INTO stock_index_future_daily_t (
        ts_code, trade_date, pre_close, pre_settle, open, high, low, close, 
        settle, vol, amount, oi, oi_chg
    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
    ON DUPLICATE KEY UPDATE
        pre_close=VALUES(pre_close),
        pre_settle=VALUES(pre_settle),
        open=VALUES(open),
        high=VALUES(high),
        low=VALUES(low),
        close=VALUES(close),
        settle=VALUES(settle),
        vol=VALUES(vol),
        amount=VALUES(amount),
        oi=VALUES(oi),
        oi_chg=VALUES(oi_chg)
    """
    
    try:
        df = df.fillna(0)
        with connection.cursor() as cursor:
            for _, row in df.iterrows():
                cursor.execute(insert_sql, (
                    row['ts_code'],
                    row['trade_date'],
                    row['pre_close'],
                    row['pre_settle'],
                    row['open'],
                    row['high'],
                    row['low'],
                    row['close'],
                    row['settle'],
                    row['vol'],
                    row['amount'],
                    row['oi'],
                    row['oi_chg']
                ))
        connection.commit()
        print(f"✅ 成功插入 {len(df)} 条数据")
        return True
    except Exception as e:
        print(f"❌ 插入数据失败: {e}")
        return False

def main():
    print("=" * 80)
    print("股指期货日数据更新")
    print("=" * 80)
    
    codes = get_stock_index_codes()
    if not codes:
        print("❌ 没有获取到股指合约代码，退出程序")
        return 1
    
    connection = get_mysql_connection()
    if not connection:
        print("❌ 数据库连接失败，退出程序")
        return 1
    
    try:
        if not create_table(connection):
            return 1
        
        # 先拉取、后清表：拉取失败时保留原有历史数据，避免回补把期货行情清空
        df = fetch_future_data(codes)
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
    print("🎉 股指期货日数据更新完成!")
    print("=" * 80)
    return 0

if __name__ == "__main__":
    sys.exit(main() or 0)
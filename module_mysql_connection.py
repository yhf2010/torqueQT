#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os

import pymysql
from pymysql import OperationalError
from typing import Optional, Dict

# 连接/读写超时（秒）：MySQL 卡住或网络异常时，避免调用方线程被无限期占住。
# 可用环境变量覆盖，长耗时报表任务可适当调大 DB_READ_TIMEOUT。
DB_CONNECT_TIMEOUT = int(os.environ.get('DB_CONNECT_TIMEOUT', '5'))
DB_READ_TIMEOUT = int(os.environ.get('DB_READ_TIMEOUT', '120'))
DB_WRITE_TIMEOUT = int(os.environ.get('DB_WRITE_TIMEOUT', '120'))
# 连接成功/关闭属于高频日志，默认静默；排查问题时设 DB_VERBOSE=1 打开
DB_VERBOSE = os.environ.get('DB_VERBOSE') == '1'


def get_mysql_connection(
    host: str = 'localhost',
    port: int = 3306,
    user: str = 'root',
    password: str = '12345678',
    database: str = 'stock_daily_db',
    charset: str = 'utf8mb4',
    connect_timeout: int = DB_CONNECT_TIMEOUT,
    read_timeout: int = DB_READ_TIMEOUT,
    write_timeout: int = DB_WRITE_TIMEOUT
) -> Optional[pymysql.connections.Connection]:
    """
    获取MySQL数据库连接
    
    :param host: 数据库主机地址，默认 localhost
    :param port: 数据库端口，默认 3306
    :param user: 数据库用户名，默认 root
    :param password: 数据库密码，默认 root
    :param database: 数据库名称，默认 stock_daily_db
    :param charset: 字符集，默认 utf8mb4
    :param connect_timeout: 建立连接超时秒数，默认 5（DB_CONNECT_TIMEOUT）
    :param read_timeout: 读超时秒数，默认 120（DB_READ_TIMEOUT）
    :param write_timeout: 写超时秒数，默认 120（DB_WRITE_TIMEOUT）
    :return: MySQL连接对象，如果连接失败返回 None
    """
    try:
        if DB_VERBOSE:
            print(f"🔌 正在连接数据库: {user}@{host}:{port}/{database}")

        connection = pymysql.connect(
            host=host,
            port=port,
            user=user,
            password=password,
            database=database,
            charset=charset,
            cursorclass=pymysql.cursors.DictCursor,
            connect_timeout=connect_timeout,
            read_timeout=read_timeout,
            write_timeout=write_timeout
        )

        if DB_VERBOSE:
            print("✅ 数据库连接成功！")
        return connection
    
    except OperationalError as e:
        print(f"❌ 数据库连接失败: {e}")
        if e.args[0] == 1049:
            print(f"提示：数据库 '{database}' 不存在，请先创建")
        elif e.args[0] == 1045:
            print("提示：用户名或密码错误")
        elif e.args[0] == 2003:
            print("提示：无法连接到MySQL服务器，请检查服务是否启动")
        return None
    except Exception as e:
        print(f"❌ 连接出错: {e}")
        return None

def close_connection(connection: pymysql.connections.Connection) -> None:
    """
    关闭数据库连接
    
    :param connection: MySQL连接对象
    """
    if connection and connection.open:
        connection.close()
        if DB_VERBOSE:
            print("🔌 数据库连接已关闭")

def test_connection() -> None:
    """
    测试数据库连接
    """
    conn = get_mysql_connection()
    
    if conn:
        try:
            # 创建游标
            with conn.cursor() as cursor:
                # 执行查询
                cursor.execute("SELECT VERSION()")
                result = cursor.fetchone()
                print(f"📊 MySQL版本: {result['VERSION()']}")
                
                # 查询数据库表
                cursor.execute("SHOW TABLES")
                tables = cursor.fetchall()
                if tables:
                    print("\n📋 数据库中的表:")
                    for table in tables:
                        print(f"  - {list(table.values())[0]}")
                else:
                    print("\n📋 数据库中没有表")
        finally:
            print("建表")
            close_connection(conn)

if __name__ == "__main__":
    test_connection()
    
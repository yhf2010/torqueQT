#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
用户股票池业务模块 (my_account_stocks.py)

职责：
  1. 建表 my_stock_t（若不存在）；
  2. 查询指定账号下所有股票（置顶行优先）；
  3. 从 stock_daily_t 实时计算区间收益指标（最高价/最低价/最大涨幅/最大跌幅/至今涨幅）；
  4. 置顶/取消置顶股票池中的股票（置顶行始终排在第一行）；
  5. 设置/清空股票标签（短线波段、中线观察、长线慢买）。

供 app.py 的 /api/my_stocks 接口调用，app.py 仅做请求转发与响应。
"""

from module_mysql_connection import get_mysql_connection, close_connection

from datetime import datetime

CREATE_TABLE_SQL = """
    CREATE TABLE IF NOT EXISTS my_stock_t (
      id INT AUTO_INCREMENT PRIMARY KEY COMMENT '主键ID',
      account VARCHAR(50) NOT NULL COMMENT '账号',
      ts_code VARCHAR(12) NOT NULL COMMENT '股票代码',
      stock_name VARCHAR(50) DEFAULT NULL COMMENT '股票名称',
      selected_date VARCHAR(8) NOT NULL COMMENT '入选日期YYYYMMDD',
      buy_price DECIMAL(10,3) DEFAULT NULL COMMENT '买入价格',
      strategy_name VARCHAR(128) DEFAULT NULL COMMENT '入选策略名称',
      note VARCHAR(255) DEFAULT NULL COMMENT '备注',
      is_top TINYINT(1) NOT NULL DEFAULT 0 COMMENT '是否置顶：1置顶 0普通',
      top_time DATETIME DEFAULT NULL COMMENT '置顶时间（置顶行按此倒序）',
      tag VARCHAR(20) NOT NULL DEFAULT '' COMMENT '股票标签：短线波段/中线观察/长线慢买，默认空',
      create_time DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
      update_time TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
      UNIQUE KEY uk_account_stock (account, ts_code)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='用户股票池表'
"""

# 兼容已建表：若 buy_price 列不存在则追加
ALTER_ADD_BUY_PRICE_SQL = """
    ALTER TABLE my_stock_t
    ADD COLUMN buy_price DECIMAL(10,3) DEFAULT NULL COMMENT '买入价格' AFTER selected_date
"""

# 兼容已建表：置顶标记与置顶时间
ALTER_ADD_IS_TOP_SQL = """
    ALTER TABLE my_stock_t
    ADD COLUMN is_top TINYINT(1) NOT NULL DEFAULT 0 COMMENT '是否置顶：1置顶 0普通' AFTER note
"""

ALTER_ADD_TOP_TIME_SQL = """
    ALTER TABLE my_stock_t
    ADD COLUMN top_time DATETIME DEFAULT NULL COMMENT '置顶时间（置顶行按此倒序）' AFTER is_top
"""

ALTER_ADD_TAG_SQL = """
    ALTER TABLE my_stock_t
    ADD COLUMN tag VARCHAR(20) NOT NULL DEFAULT ''
    COMMENT '股票标签：短线波段/中线观察/长线慢买，默认空' AFTER top_time
"""

VALID_STOCK_TAGS = ('短线波段', '中线观察', '长线慢买')

SELECT_STOCKS_SQL = """
    SELECT account, ts_code, stock_name, selected_date, buy_price, strategy_name, note,
           is_top, top_time, tag
    FROM my_stock_t WHERE account = %s
    ORDER BY is_top DESC, top_time DESC, selected_date DESC, ts_code
"""

# 批量加入股票池：buy_price 取入选日收盘价，已存在则更新
INSERT_STOCK_SQL = """
    INSERT INTO my_stock_t (account, ts_code, stock_name, selected_date, buy_price, strategy_name, tag)
    VALUES (%s, %s, %s, %s, %s, %s, %s)
    ON DUPLICATE KEY UPDATE
      stock_name = VALUES(stock_name),
      selected_date = VALUES(selected_date),
      buy_price = VALUES(buy_price),
      strategy_name = VALUES(strategy_name),
      tag = IF(VALUES(tag) = '', tag, VALUES(tag)),
      update_time = CURRENT_TIMESTAMP
"""

BASE_CLOSE_SQL = "SELECT close FROM stock_daily_t WHERE ts_code=%s AND trade_date=%s"

FUTURE_CLOSES_SQL = """
    SELECT close FROM stock_daily_t
    WHERE ts_code=%s AND trade_date>=%s AND close>0
    ORDER BY trade_date ASC
"""


def get_account_stocks(account):
    """查询指定账号的股票池，并从 stock_daily_t 实时计算区间收益指标。

    排序：置顶行优先（按置顶时间倒序），其余按入选日期倒序。

    参数：
      account: 账号

    返回：
      {'account': ..., 'total': N, 'rows': [...]} 或 {'error': '...'}
    """
    conn = get_mysql_connection()
    if not conn:
        return {'error': '数据库连接失败'}

    try:
        with conn.cursor() as cursor:
            cursor.execute(CREATE_TABLE_SQL)
            for sql in (ALTER_ADD_BUY_PRICE_SQL, ALTER_ADD_IS_TOP_SQL, ALTER_ADD_TOP_TIME_SQL,
                 ALTER_ADD_TAG_SQL):
                try:
                    cursor.execute(sql)
                except Exception:
                    pass  # 列已存在，忽略

            cursor.execute(SELECT_STOCKS_SQL, (account,))
            stocks = list(cursor.fetchall())

            results = []
            for s in stocks:
                ts_code = s['ts_code']
                sd = s['selected_date']

                cursor.execute(BASE_CLOSE_SQL, (ts_code, sd))
                base_row = cursor.fetchone()
                base_close = float(base_row['close']) if base_row and base_row['close'] else None

                cursor.execute(FUTURE_CLOSES_SQL, (ts_code, sd))
                closes = [float(r['close']) for r in cursor.fetchall()]

                row = {
                    'account': s['account'],
                    'ts_code': ts_code,
                    'stock_name': s['stock_name'],
                    'selected_date': sd,
                    'buy_price': float(s['buy_price']) if s.get('buy_price') else None,
                    'strategy_name': s.get('strategy_name'),
                    'note': s.get('note'),
                    'is_top': int(s.get('is_top') or 0),
                    'top_time': str(s['top_time']) if s.get('top_time') else None,
                    'tag': s.get('tag') or '',
                    'base_close': round(base_close, 2) if base_close else None,
                    'latest_close': round(closes[-1], 2) if closes else None,
                    'max_close': round(max(closes), 2) if closes else None,
                    'min_close': round(min(closes), 2) if closes else None,
                }
                # 收益计算基准：优先用买入价，无则用入选日收盘价
                ref_price = row['buy_price'] or base_close
                if ref_price and closes:
                    row['max_gain'] = round((max(closes) / ref_price - 1) * 100, 2)
                    row['max_drop'] = round((min(closes) / ref_price - 1) * 100, 2)
                    row['gain_to_date'] = round((closes[-1] / ref_price - 1) * 100, 2)
                else:
                    row['max_gain'] = row['max_drop'] = row['gain_to_date'] = None
                results.append(row)

        return {'account': account, 'total': len(results), 'rows': results}
    except Exception as e:
        return {'error': str(e)}
    finally:
        close_connection(conn)


def add_to_my_stocks(account, stocks):
    """批量将股票加入指定账号的股票池。

    参数：
      account: 账号
      stocks: [{ts_code, stock_name, selected_date, strategy_name}, ...]

    返回：
      {'ok': True, 'count': N} 或 {'error': '...'}
    """
    if not account:
        return {'error': '账号不能为空'}
    if not stocks or not isinstance(stocks, list):
        return {'error': '股票列表为空'}

    conn = get_mysql_connection()
    if not conn:
        return {'error': '数据库连接失败'}

    try:
        with conn.cursor() as cursor:
            cursor.execute(CREATE_TABLE_SQL)
            for sql in (ALTER_ADD_BUY_PRICE_SQL, ALTER_ADD_IS_TOP_SQL, ALTER_ADD_TOP_TIME_SQL,
                 ALTER_ADD_TAG_SQL):
                try:
                    cursor.execute(sql)
                except Exception:
                    pass  # 列已存在，忽略

            count = 0
            for s in stocks:
                ts_code = (s.get('ts_code') or '').strip()
                selected_date = (s.get('selected_date') or '').strip()
                if not ts_code or not selected_date:
                    continue
                stock_name = (s.get('stock_name') or '').strip() or None
                strategy_name = (s.get('strategy_name') or '').strip() or None
                tag = (s.get('tag') or '').strip()
                # 查入选日收盘价作为买入价
                cursor.execute(BASE_CLOSE_SQL, (ts_code, selected_date))
                close_row = cursor.fetchone()
                buy_price = float(close_row['close']) if close_row and close_row['close'] else None
                cursor.execute(INSERT_STOCK_SQL,
                               (account, ts_code, stock_name, selected_date, buy_price,
                                strategy_name, tag))
                count += 1
            conn.commit()
        return {'ok': True, 'count': count}
    except Exception as e:
        return {'error': str(e)}
    finally:
        close_connection(conn)


DELETE_STOCK_SQL = "DELETE FROM my_stock_t WHERE account = %s AND ts_code = %s"


def remove_from_my_stocks(account, ts_codes):
    """从指定账号的股票池中移除股票。

    参数：
      account: 账号
      ts_codes: [ts_code, ...]

    返回：
      {'ok': True, 'count': N} 或 {'error': '...'}
    """
    if not account:
        return {'error': '账号不能为空'}
    if not ts_codes or not isinstance(ts_codes, list):
        return {'error': '股票代码列表为空'}

    conn = get_mysql_connection()
    if not conn:
        return {'error': '数据库连接失败'}

    try:
        with conn.cursor() as cursor:
            count = 0
            for code in ts_codes:
                code = (code or '').strip()
                if not code:
                    continue
                cursor.execute(DELETE_STOCK_SQL, (account, code))
                count += cursor.rowcount
            conn.commit()
        return {'ok': True, 'count': count}
    except Exception as e:
        return {'error': str(e)}
    finally:
        close_connection(conn)


UPDATE_TOP_SQL = """
    UPDATE my_stock_t SET is_top = %s, top_time = %s
    WHERE account = %s AND ts_code = %s
"""


def set_top_stock(account, ts_code, pinned=True):
    """将股票池中的某只股票置顶/取消置顶。

    置顶行在列表中始终排在最前（多只置顶时按置顶时间倒序）。

    参数：
      account: 账号
      ts_code: 股票代码
      pinned:  True 置顶 / False 取消置顶

    返回：
      {'ok': True, 'ts_code': ..., 'pinned': bool, 'top_time': ...} 或 {'error': '...'}
    """
    if not account:
        return {'error': '账号不能为空'}
    ts_code = (ts_code or '').strip()
    if not ts_code:
        return {'error': '股票代码不能为空'}

    conn = get_mysql_connection()
    if not conn:
        return {'error': '数据库连接失败'}

    try:
        top_time = datetime.now().strftime('%Y-%m-%d %H:%M:%S') if pinned else None
        with conn.cursor() as cursor:
            for sql in (ALTER_ADD_IS_TOP_SQL, ALTER_ADD_TOP_TIME_SQL):
                try:
                    cursor.execute(sql)
                except Exception:
                    pass  # 列已存在，忽略
            cursor.execute(UPDATE_TOP_SQL,
                           (1 if pinned else 0, top_time, account, ts_code))
            if cursor.rowcount == 0:
                return {'error': '该股票不在股票池中'}
            conn.commit()
        return {'ok': True, 'ts_code': ts_code, 'pinned': bool(pinned),
                'top_time': top_time}
    except Exception as e:
        return {'error': str(e)}
    finally:
        close_connection(conn)


UPDATE_TAG_SQL = "UPDATE my_stock_t SET tag = %s WHERE account = %s AND ts_code = %s"


def set_stock_tag(account, ts_code, tag=''):
    """设置或清空股票池标签；标签仅允许短线波段、中线观察、长线慢买。

    参数：
      account: 账号
      ts_code: 股票代码
      tag: 标签名称，空字符串表示清空

    返回：
      {'ok': True, 'ts_code': ..., 'tag': ...} 或 {'error': '...'}
    """
    if not account:
        return {'error': '账号不能为空'}
    ts_code = (ts_code or '').strip()
    tag = (tag or '').strip()
    if not ts_code:
        return {'error': '股票代码不能为空'}
    if tag and tag not in VALID_STOCK_TAGS:
        return {'error': '标签须为短线波段、中线观察、长线慢买或空'}

    conn = get_mysql_connection()
    if not conn:
        return {'error': '数据库连接失败'}

    try:
        with conn.cursor() as cursor:
            try:
                cursor.execute(ALTER_ADD_TAG_SQL)
            except Exception:
                pass  # 列已存在，忽略
            cursor.execute("SELECT 1 AS n FROM my_stock_t WHERE account=%s AND ts_code=%s LIMIT 1",
                           (account, ts_code))
            if not cursor.fetchone():
                return {'error': '该股票不在股票池中'}
            cursor.execute(UPDATE_TAG_SQL, (tag, account, ts_code))
            conn.commit()
        return {'ok': True, 'ts_code': ts_code, 'tag': tag}
    except Exception as e:
        return {'error': str(e)}
    finally:
        close_connection(conn)

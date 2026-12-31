#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
选股结果入库公共模块（module_insert_strategy_selected_record.py）

功能：
  将各选股程序（select_*.py / find_*.py）的选股结果统一写入
  strategy_selected_stock_daily_t 表，便于后续回测。

写入规则：
  1. 主键为 (ts_code, selected_date)。
  2. 主键冲突时，不新增行，而是把新策略追加到已有行的 strategy 字段，
     多个策略用逗号分隔（同一策略已存在则不重复追加）。
  3. selected 语义：任一策略选中即为 1；原行为 0 且新策略 selected=1 时更新为 1。
  4. stock_name 为股票名称：优先取 rows 中显式传入的 'stock_name'，
     未传时按 ts_code 从 stock_info_t 表自动解析；历史缺失名称会在迁移时回填。
  5. max_gain_10d / max_down_10d / max_down_20d / max_gain_20d 字段预留
     （回测程序 backtest_strategy_results.py 另行回填），本模块不计算。
  6. similarity 为相似选股类策略（余弦/DTW/5日均线相似）的相似度因子：
     rows 中传 'similarity' 即写入；不传或为 None 时保留表中已有值。
  7. industry 为行业分类（JSON 字符串数组）：rows 中传 'industry'（字符串或列表）
     优先，否则按 ts_code 从 stock_info_t 解析；为空时保留表中已有值。
  8. template_stock_name 为模版股票名称（以股选股策略的目标股票名称）：
     rows 中传 'template_stock_name' 即写入；不传或为空时保留表中已有值。

用法：
  from module_insert_strategy_selected_record import record_selected_stocks
  record_selected_stocks('turn_bottom',
                         [{'ts_code': '600000.SH', 'selected': 1}, ...],
                         '20260914')
"""

import json
import sys
import os

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from module_mysql_connection import get_mysql_connection, close_connection

# 建表语句：已存在则直接复用
CREATE_TABLE_SQL = """
    CREATE TABLE IF NOT EXISTS strategy_selected_stock_daily_t (
      ts_code VARCHAR(12) NOT NULL COMMENT '股票代码',
      stock_name VARCHAR(50) NULL COMMENT '股票名称(来自stock_info_t，可空)',
      selected_date VARCHAR(8) NOT NULL COMMENT '入选日期(股票被策略选中并写入表的日期)',
      compute_date VARCHAR(8) NULL COMMENT '结果回填日期(回填10日涨跌幅和同期指数涨幅指标的日期)',
      strategy VARCHAR(128) NOT NULL COMMENT '选股策略，多个用逗号分隔(如2wave_daily,2wave_w23)',
      selected TINYINT NOT NULL DEFAULT 1 COMMENT '是否被选中(0:否,1:是)，任一策略选中即为1',
      similarity FLOAT NULL COMMENT '相似度(相似选股策略的相似度因子，非相似策略为空)',
      industry JSON NULL COMMENT '行业分类(字符串数组，如 ["半导体"])',
      template_stock_name VARCHAR(50) NULL COMMENT '模版股票名称(以股选股策略的目标股票名称)',
      max_gain_10d FLOAT NULL COMMENT '10个交易日中最大涨幅(%)',
      max_down_10d FLOAT NULL COMMENT '10个交易日中最大跌幅(%)',
      max_down_20d FLOAT NULL COMMENT '20个交易日中最大跌幅(%)',
      max_gain_20d FLOAT NULL COMMENT '20个交易日中最大涨幅(%)',
      created_at DATETIME DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
      updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
      PRIMARY KEY (ts_code, selected_date)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
      COMMENT='每日选股结果记录表(便于回测)'
"""

# 写入语句：主键冲突时追加策略（逗号分隔，不重复追加），selected 取"任一选中即为1"
# stock_name：已有值则保留，为空时用本次新值补齐
# similarity：本次有新值时覆盖，为 NULL 时保留原值（不覆盖其他相似策略写入的值）
# template_stock_name：已有值则保留，为空时用本次新值补齐
UPSERT_SQL = """
    INSERT INTO strategy_selected_stock_daily_t
      (ts_code, stock_name, selected_date, strategy, selected, similarity, industry,
       template_stock_name)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s) AS new
    ON DUPLICATE KEY UPDATE
      strategy_selected_stock_daily_t.strategy = IF(
          FIND_IN_SET(new.strategy, strategy_selected_stock_daily_t.strategy) > 0,
          strategy_selected_stock_daily_t.strategy,
          CONCAT(strategy_selected_stock_daily_t.strategy, ',', new.strategy)),
      strategy_selected_stock_daily_t.selected = IF(
          strategy_selected_stock_daily_t.selected = 1, 1, new.selected),
      strategy_selected_stock_daily_t.stock_name = COALESCE(
          NULLIF(strategy_selected_stock_daily_t.stock_name, ''), new.stock_name),
      strategy_selected_stock_daily_t.similarity = IF(
          new.similarity IS NULL,
          strategy_selected_stock_daily_t.similarity, new.similarity),
      strategy_selected_stock_daily_t.industry = IF(
          new.industry IS NULL,
          strategy_selected_stock_daily_t.industry, new.industry),
      strategy_selected_stock_daily_t.template_stock_name = COALESCE(
          NULLIF(strategy_selected_stock_daily_t.template_stock_name, ''),
          new.template_stock_name)
"""

# 旧表增量迁移：缺 stock_name 列时 ADD COLUMN（不重建表，保留既有数据）
ENSURE_STOCK_NAME_COLUMN_SQL = """
    SELECT COUNT(*) AS cnt
    FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'strategy_selected_stock_daily_t'
      AND COLUMN_NAME = 'stock_name'
"""

ADD_STOCK_NAME_COLUMN_SQL = """
    ALTER TABLE strategy_selected_stock_daily_t
      ADD COLUMN stock_name VARCHAR(50) NULL
      COMMENT '股票名称(来自stock_info_t，可空)' AFTER ts_code
"""

# 历史数据回填：按 ts_code 从 stock_info_t 匹配股票名称
# 注意：本表为 utf8mb4_0900_ai_ci，stock_info_t 为 utf8mb4_unicode_ci，
# JOIN 比较需显式统一排序规则，否则报 Illegal mix of collations
BACKFILL_STOCK_NAME_SQL = """
    UPDATE strategy_selected_stock_daily_t s
    JOIN stock_info_t i
      ON s.ts_code = i.ts_code COLLATE utf8mb4_0900_ai_ci
    SET s.stock_name = i.stock_name
    WHERE s.stock_name IS NULL OR s.stock_name = ''
"""


# 旧表增量迁移：缺 similarity（相似度）列时 ADD COLUMN
ENSURE_SIMILARITY_COLUMN_SQL = """
    SELECT COUNT(*) AS cnt
    FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'strategy_selected_stock_daily_t'
      AND COLUMN_NAME = 'similarity'
"""

ADD_SIMILARITY_COLUMN_SQL = """
    ALTER TABLE strategy_selected_stock_daily_t
      ADD COLUMN similarity FLOAT NULL
      COMMENT '相似度(相似选股策略的相似度因子，非相似策略为空)' AFTER selected
"""


def _ensure_stock_name_column(cursor):
    """旧表结构增量升级：缺 stock_name 列时加列并回填历史记录的股票名称。"""
    cursor.execute(ENSURE_STOCK_NAME_COLUMN_SQL)
    if cursor.fetchone()['cnt'] > 0:
        return
    cursor.execute(ADD_STOCK_NAME_COLUMN_SQL)
    try:
        cursor.execute(BACKFILL_STOCK_NAME_SQL)
        print(f"✅ 已新增 stock_name 列并回填历史记录股票名称 {cursor.rowcount} 条")
    except Exception as e:
        # stock_info_t 不存在等情况下不阻断主流程，后续写入时仍会按可用来源解析
        print(f"⚠️ 历史股票名称回填跳过: {e}")


def _ensure_similarity_column(cursor):
    """旧表结构增量升级：缺 similarity（相似度）列时加列。"""
    cursor.execute(ENSURE_SIMILARITY_COLUMN_SQL)
    if cursor.fetchone()['cnt'] > 0:
        return
    cursor.execute(ADD_SIMILARITY_COLUMN_SQL)
    print("✅ 已新增 similarity 列（相似度因子）")


# 旧表增量迁移：缺 industry（行业分类，JSON 字符串数组）列时 ADD COLUMN
ENSURE_INDUSTRY_COLUMN_SQL = """
    SELECT COUNT(*) AS cnt
    FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'strategy_selected_stock_daily_t'
      AND COLUMN_NAME = 'industry'
"""

ADD_INDUSTRY_COLUMN_SQL = """
    ALTER TABLE strategy_selected_stock_daily_t
      ADD COLUMN industry JSON NULL
      COMMENT '行业分类(字符串数组，如 ["半导体"])' AFTER similarity
"""

# 历史数据回填：按 ts_code 从 stock_info_t 匹配行业，存为单元素 JSON 数组
BACKFILL_INDUSTRY_SQL = """
    UPDATE strategy_selected_stock_daily_t s
    JOIN stock_info_t i
      ON s.ts_code = i.ts_code COLLATE utf8mb4_0900_ai_ci
    SET s.industry = JSON_ARRAY(i.industry)
    WHERE s.industry IS NULL AND i.industry IS NOT NULL AND i.industry <> ''
"""


def _ensure_industry_column(cursor):
    """旧表结构增量升级：缺 industry（行业分类）列时加列并回填历史记录。"""
    cursor.execute(ENSURE_INDUSTRY_COLUMN_SQL)
    if cursor.fetchone()['cnt'] > 0:
        return
    cursor.execute(ADD_INDUSTRY_COLUMN_SQL)
    try:
        cursor.execute(BACKFILL_INDUSTRY_SQL)
        print(f"✅ 已新增 industry 列并回填历史记录行业 {cursor.rowcount} 条")
    except Exception as e:
        print(f"⚠️ 历史行业回填跳过: {e}")


# 旧表增量迁移：缺 template_stock_name（模版股票名称）列时 ADD COLUMN
ENSURE_TEMPLATE_STOCK_NAME_COLUMN_SQL = """
    SELECT COUNT(*) AS cnt
    FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'strategy_selected_stock_daily_t'
      AND COLUMN_NAME = 'template_stock_name'
"""

ADD_TEMPLATE_STOCK_NAME_COLUMN_SQL = """
    ALTER TABLE strategy_selected_stock_daily_t
      ADD COLUMN template_stock_name VARCHAR(50) NULL
      COMMENT '模版股票名称(以股选股策略的目标股票名称)' AFTER industry
"""


def _ensure_template_stock_name_column(cursor):
    """旧表结构增量升级：缺 template_stock_name（模版股票名称）列时加列。"""
    cursor.execute(ENSURE_TEMPLATE_STOCK_NAME_COLUMN_SQL)
    if cursor.fetchone()['cnt'] > 0:
        return
    cursor.execute(ADD_TEMPLATE_STOCK_NAME_COLUMN_SQL)
    print("✅ 已新增 template_stock_name 列（模版股票名称）")


def _fetch_industry_map(cursor, ts_codes):
    """按 ts_code 批量从 stock_info_t 解析行业，返回 {ts_code: industry}。"""
    industry_map = {}
    codes = list(dict.fromkeys(c for c in ts_codes if c))
    if not codes:
        return industry_map
    try:
        placeholders = ','.join(['%s'] * len(codes))
        cursor.execute(
            f"SELECT ts_code, industry FROM stock_info_t "
            f"WHERE ts_code IN ({placeholders})", codes)
        for row in cursor.fetchall():
            if row.get('industry'):
                industry_map[row['ts_code']] = row['industry']
    except Exception as e:
        print(f"⚠️ 从 stock_info_t 解析行业失败: {e}")
    return industry_map


def _industry_json(value):
    """把行业（字符串 / 字符串列表）统一转成 JSON 字符串数组文本；空值返回 None。"""
    if value is None:
        return None
    if isinstance(value, (list, tuple, set)):
        items = [str(v).strip() for v in value if v and str(v).strip()]
    else:
        items = [str(value).strip()] if str(value).strip() else []
    return json.dumps(items, ensure_ascii=False) if items else None


def _fetch_stock_name_map(cursor, ts_codes):
    """按 ts_code 批量从 stock_info_t 解析股票名称，返回 {ts_code: stock_name}。"""
    name_map = {}
    codes = list(dict.fromkeys(c for c in ts_codes if c))
    if not codes:
        return name_map
    try:
        placeholders = ','.join(['%s'] * len(codes))
        cursor.execute(
            f"SELECT ts_code, stock_name FROM stock_info_t "
            f"WHERE ts_code IN ({placeholders})", codes)
        for row in cursor.fetchall():
            if row.get('stock_name'):
                name_map[row['ts_code']] = row['stock_name']
    except Exception as e:
        print(f"⚠️ 从 stock_info_t 解析股票名称失败: {e}")
    return name_map


def _ensure_schema(conn):
    """建表与补列（DDL 在 MySQL 中会隐式提交）单独执行并提交。

    必须与「删除旧结果 + 写入新结果」的数据事务分开：若 DDL 混在数据事务里，
    隐式提交会让 DELETE 提前落盘，后续写入失败时 rollback 无法恢复已删除数据。
    """
    with conn.cursor() as cursor:
        cursor.execute(CREATE_TABLE_SQL)
        _ensure_stock_name_column(cursor)
        _ensure_similarity_column(cursor)
        _ensure_industry_column(cursor)
        _ensure_template_stock_name_column(cursor)
    conn.commit()


def _remove_strategy_rows(cursor, strategy, selection_date):
    """从当天记录中剥离本策略名：行内还有其它策略时保留该行，剥离后为空才删行。

    这样重跑单个策略不会连带删除同交易日被其它策略选中的记录与已回填指标。
    """
    cursor.execute(
        "UPDATE strategy_selected_stock_daily_t SET strategy = TRIM(BOTH ',' FROM "
        "REPLACE(CONCAT(',', strategy, ','), CONCAT(',', %s, ','), ',')) "
        "WHERE selected_date = %s AND FIND_IN_SET(%s, strategy) > 0",
        (strategy, selection_date, strategy))
    cursor.execute(
        "DELETE FROM strategy_selected_stock_daily_t "
        "WHERE selected_date = %s AND strategy = ''",
        (selection_date,))


def record_selected_stocks(strategy, rows, selection_date):
    """选股结果入库 strategy_selected_stock_daily_t（便于回测）。

    参数：
      strategy       策略名，如 '2wave_daily'、'turn_bottom'
      rows           [{'ts_code': '600000.SH', 'selected': 1,
                       'stock_name': '浦发银行'(可选)}, ...]
                     传空列表表示「当天该策略选出 0 只」，仅清理本策略旧记录
      selection_date 选股目标日 'YYYYMMDD'（取数据中最新交易日）

    股票名称解析优先级：rows 中显式传入的 'stock_name' > stock_info_t 按
    ts_code 自动解析；两者都没有时该字段写入 NULL。
    行业解析同理：rows 中 'industry'（字符串或字符串列表）> stock_info_t 自动解析，
    统一以 JSON 字符串数组写入 industry 字段。
    template_stock_name（模版股票名称）直接取 rows 中的 'template_stock_name'，
    由以股选股脚本传入其目标股票名称。
    主键冲突时将该策略追加到 strategy 字段（逗号分隔，已存在不重复追加）。

    事务边界：建表/补列先以独立事务提交（见 _ensure_schema），
    随后「剥离本策略旧记录 + 批量写入新记录」在同一事务内完成，
    保证写入失败时旧结果不会被删除（整体回滚）。
    """
    if not strategy or not selection_date:
        return
    rows = rows or []
    conn = get_mysql_connection()
    if not conn:
        print("❌ 选股结果入库失败：数据库连接失败")
        return
    try:
        _ensure_schema(conn)
        with conn.cursor() as cursor:
            # 先剥离本策略在当天的旧记录（保留其它策略共选的行），避免条件变更后残留
            _remove_strategy_rows(cursor, strategy, selection_date)
            if not rows:
                conn.commit()
                print(f"✅ 当天无选股结果: strategy={strategy} selected_date={selection_date} "
                      f"（已清除该策略旧记录）")
                return
            codes = [r.get('ts_code') for r in rows]
            name_map = _fetch_stock_name_map(cursor, codes)
            industry_map = _fetch_industry_map(cursor, codes)
            values = [
                (r['ts_code'],
                 r.get('stock_name') or name_map.get(r['ts_code']),
                 selection_date, strategy,
                 int(r.get('selected', 1)),
                 None if r.get('similarity') is None else float(r['similarity']),
                 _industry_json(r.get('industry') or industry_map.get(r['ts_code'])),
                 r.get('template_stock_name'))
                for r in rows
            ]
            cursor.executemany(UPSERT_SQL, values)
        conn.commit()
        n1 = sum(1 for r in rows if r.get('selected', 1))
        nn = sum(1 for v in values if v[1])
        print(f"✅ 选股结果已入库: strategy={strategy} selected_date={selection_date} "
              f"共{len(rows)}条(selected=1共{n1}条, 含股票名称{nn}条)")
    except Exception as e:
        print(f"❌ 选股结果入库失败: {e}")
        conn.rollback()
    finally:
        close_connection(conn)

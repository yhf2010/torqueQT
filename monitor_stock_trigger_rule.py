#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""股票监控预警扫描任务。

扫描 stock_monitor_rule_t 中所有处于有效期内的监控规则，按最新交易日行情判断
是否触发预警；触发后写入 stock_monitor_log_t（同一规则同一交易日只记录一次）。
写入后滚动清理：仅保留最近 KEEP_TRADE_DAYS（默认 2）个交易日的预警记录，
即每次写入最新交易日后删除最早一个交易日的记录。

规则类型（rule_type）：
  - break_resistance：放量突破压力位（收盘价上穿压力位 且（成交量≥前N日均量的M倍 或 涨幅≥X%））
  - break_support   ：放量跌破支撑位（收盘价下穿支撑位 且（成交量≥前N日均量的M倍 或 跌幅≥X%））
  - volume_surge    ：放量大阳（成交额>前N日均额的M倍 且 涨幅>X%）
  - pct_change      ：涨跌幅异动（涨幅≥N% 或 跌幅≥M%）
  - price_break     ：放量突破固定价格（收盘价>设定价格 且 涨幅>设定涨幅）
  - shrink_to_support：缩量到达支撑位（收盘价<支撑位×(1+X%)，仅设上限不限制下限；且 成交量<前N日均量的M倍）
  - near_resistance  ：股价接近压力位（收盘价≤压力位 且 距压力位不超过X%）
  - ma5_slope_gt     ：MA5 斜率角度（近N个交易日 MA5 起止夹角>X°；夹角口径与 K 线「测斜率」一致：
                       tanθ = 日均涨跌幅%）

用法：
  python3 monitor_stock_trigger_rule.py            # 使用全市场最新交易日
  python3 monitor_stock_trigger_rule.py 20261127   # 指定交易日（YYYYMMDD / YYYY-MM-DD）
"""

import json
import math
import sys
from datetime import datetime

from module_mysql_connection import get_mysql_connection, close_connection

# 预警记录滚动保留的交易日数：每次扫描写入最新交易日后，删除更早交易日的记录
KEEP_TRADE_DAYS = 2

RULE_TYPE_NAMES = {
    'break_resistance': '放量突破压力位',
    'break_support': '放量跌破支撑位',
    'volume_surge': '放量大阳',
    'pct_change': '涨跌幅异动',
    'price_break': '放量突破固定价格',
    'shrink_to_support': '股价缩量到达支撑位',
    'near_resistance': '股价接近压力位',
    'ma5_slope_gt': 'MA5斜率角度',
}


def norm_trade_date(raw):
    """把命令行交易日参数规范为 YYYYMMDD；空值返回 None。"""
    s = (raw or '').strip()
    if not s:
        return None
    for fmt in ('%Y%m%d', '%Y-%m-%d'):
        try:
            return datetime.strptime(s, fmt).strftime('%Y%m%d')
        except ValueError:
            continue
    raise SystemExit(f'❌ 交易日参数格式错误: {raw}（应为 YYYYMMDD 或 YYYY-MM-DD）')


def date_iso(trade_date):
    """YYYYMMDD → YYYY-MM-DD。"""
    return f'{trade_date[:4]}-{trade_date[4:6]}-{trade_date[6:8]}'


def parse_levels(text):
    """TEXT(JSON 数组) → float 列表；空/非法值返回空数组。"""
    if not text:
        return []
    try:
        arr = json.loads(text)
    except (TypeError, ValueError):
        return []
    if not isinstance(arr, list):
        return []
    out = []
    for x in arr:
        try:
            out.append(float(x))
        except (TypeError, ValueError):
            continue
    return out


def load_latest_levels(cur, ts_code):
    """取该股票保存在 stock_line_t 中的压力位/支撑位（跳过空记录）。"""
    cur.execute("""
        SELECT resistance_levels, support_levels
        FROM stock_line_t
        WHERE ts_code = %s
          AND ((resistance_levels IS NOT NULL AND resistance_levels NOT IN ('', '[]'))
            OR (support_levels IS NOT NULL AND support_levels NOT IN ('', '[]')))
        LIMIT 1
    """, (ts_code,))
    row = cur.fetchone() or {}
    return parse_levels(row.get('resistance_levels')), parse_levels(row.get('support_levels'))


def load_recent_rows(cur, ts_code, trade_date, limit):
    """取该代码不晚于目标交易日的最近 limit 条日线（按日期倒序）。

    个股读 stock_daily_t；指数（如 000985.CSI）在个股表中无数据时回退 index_daily_t。
    index_daily_t 的价格/涨跌幅为 DECIMAL，统一转 float 后再参与计算。
    """
    sql = ("SELECT trade_date, close, pre_close, pct_chg, vol, amount "
           "FROM %s WHERE ts_code = %%s AND trade_date <= %%s "
           "ORDER BY trade_date DESC LIMIT %%s")

    def _num(v):
        try:
            return float(v) if v is not None else None
        except (TypeError, ValueError):
            return None

    def _norm(rows):
        return [{
            'trade_date': str(r['trade_date']),
            'close': _num(r.get('close')),
            'pre_close': _num(r.get('pre_close')),
            'pct_chg': _num(r.get('pct_chg')),
            'vol': _num(r.get('vol')),
            'amount': _num(r.get('amount')),
        } for r in rows]

    cur.execute(sql % 'stock_daily_t', (ts_code, trade_date, limit))
    rows = cur.fetchall()
    if rows:
        return _norm(rows)
    cur.execute(sql % 'index_daily_t', (ts_code, trade_date, limit))
    return _norm(cur.fetchall())


def evaluate_rule(rule, rows, resistance, support, trade_date):
    """判断单条规则是否在目标交易日触发，返回 (是否触发, 触发详情)。"""
    if not rows:
        return False, ''
    latest = rows[0]
    if latest.get('trade_date') != trade_date:
        return False, ''   # 当日无行情（停牌/数据未更新）不触发
    close = latest.get('close')
    pct = latest.get('pct_chg')
    vol = latest.get('vol')
    amt = latest.get('amount')
    if close is None:
        return False, ''
    prev_close = latest.get('pre_close')
    if prev_close is None and len(rows) > 1:
        prev_close = rows[1].get('close')

    try:
        params = json.loads(rule.get('rule_params') or '{}')
    except (TypeError, ValueError):
        params = {}

    rule_type = rule.get('rule_type')

    if rule_type in ('break_resistance', 'break_support'):
        n = int(params.get('n') or 0)
        m = float(params.get('m') or 0)
        pct_th = float(params.get('pct') or 0)
        # 条件一：放量（成交量≥前N日均量的M倍）
        vol_ok, vol_txt = False, ''
        if n > 0 and m > 0 and vol is not None and len(rows) > n:
            hist = [r.get('vol') for r in rows[1:1 + n] if r.get('vol') is not None]
            if len(hist) >= n:
                avg_vol = sum(hist) / n
                if avg_vol > 0 and vol >= avg_vol * m:
                    vol_ok = True
                    vol_txt = f'成交量≥前{n}日均量的{m:g}倍（{vol / avg_vol:.2f}倍，均量{avg_vol:.0f}）'
        # 条件二：涨跌幅（突破看涨幅，跌破看跌幅）
        pct_ok, pct_txt = False, ''
        if pct_th > 0 and pct is not None:
            if rule_type == 'break_resistance' and pct >= pct_th:
                pct_ok = True
                pct_txt = f'涨幅{pct:.2f}%≥{pct_th:g}%'
            elif rule_type == 'break_support' and pct <= -pct_th:
                pct_ok = True
                pct_txt = f'跌幅{abs(pct):.2f}%≥{pct_th:g}%'
        # 两个条件满足其一即可
        if not (vol_ok or pct_ok):
            return False, ''
        if prev_close is None:
            return False, ''
        cond_txt = '且'.join([t for t in (vol_txt, pct_txt) if t])
        if rule_type == 'break_resistance':
            crossed = [lv for lv in resistance if prev_close < lv < close]
            if not crossed:
                return False, ''
            level = max(crossed)
            return True, f'收盘{close:.2f}突破压力位{level:.2f}，{cond_txt}'
        crossed = [lv for lv in support if close < lv < prev_close]
        if not crossed:
            return False, ''
        level = min(crossed)
        return True, f'收盘{close:.2f}跌破支撑位{level:.2f}，{cond_txt}'

    if rule_type == 'volume_surge':
        n = int(params.get('n') or 0)
        m = float(params.get('m') or 0)
        pct_th = float(params.get('pct') or 0)
        if n <= 0 or m <= 0 or pct_th <= 0 or amt is None or pct is None:
            return False, ''
        if len(rows) <= n:
            return False, ''
        hist = [r.get('amount') for r in rows[1:1 + n] if r.get('amount') is not None]
        if len(hist) < n:
            return False, ''
        avg_amt = sum(hist) / n
        if avg_amt <= 0 or amt <= avg_amt * m:
            return False, ''
        if pct <= pct_th:
            return False, ''
        return True, (f'成交额{amt / avg_amt:.2f}倍>前{n}日均额的{m:g}倍，'
                      f'涨幅{pct:.2f}%>{pct_th:g}%')

    if rule_type == 'pct_change':
        if pct is None:
            return False, ''
        up = float(params.get('up') or 0)
        down = float(params.get('down') or 0)
        if up > 0 and pct >= up:
            return True, f'涨幅{pct:.2f}%≥{up:g}%'
        if down > 0 and pct <= -down:
            return True, f'跌幅{pct:.2f}%≤-{down:g}%'
        return False, ''

    if rule_type == 'price_break':
        price = float(params.get('price') or 0)
        pct_cond = float(params.get('pct') or 0)
        if price <= 0 or pct is None:
            return False, ''
        if close > price and pct > pct_cond:
            return True, f'收盘{close:.2f}突破{price:g}，涨幅{pct:.2f}%>{pct_cond:g}%'
        return False, ''

    if rule_type == 'near_resistance':
        pct_band = float(params.get('pct') or 0)
        if pct_band <= 0:
            return False, ''
        # 取收盘价上方最近的压力位，要求 收盘价 ≤ 压力位 且距离不超过 pct_band%
        above = [lv for lv in resistance if lv and lv >= close]
        if not above:
            return False, ''
        level = min(above)
        dist = (level - close) / level * 100
        if dist > pct_band + 1e-9:
            return False, ''
        return True, (f'收盘{close:.2f}接近压力位{level:.2f}'
                      f'（距压力位{dist:.2f}%≤{pct_band:g}%）')

    if rule_type == 'shrink_to_support':
        n = int(params.get('n') or 0)
        m = float(params.get('m') or 0)
        pct_band = float(params.get('pct') or 0)
        if n <= 0 or m <= 0 or pct_band <= 0 or vol is None:
            return False, ''
        # 价格条件只设上限：收盘价 < 支撑位×(1+pct_band%)，不限制下限
        # （取最高支撑位，若有任一支撑位满足上限即视为“到达支撑位”）
        valid = [lv for lv in support if lv and lv > 0]
        if not valid:
            return False, ''
        level = max(valid)
        dist = (close - level) / level * 100
        upper = level * (1 + pct_band / 100.0)
        if close >= upper:
            return False, ''
        # 缩量：当日成交量小于前 n 日均量的 m 倍
        if len(rows) <= n:
            return False, ''
        hist = [r.get('vol') for r in rows[1:1 + n] if r.get('vol') is not None]
        if len(hist) < n:
            return False, ''
        avg_vol = sum(hist) / n
        if avg_vol <= 0 or vol >= avg_vol * m:
            return False, ''
        return True, (f'收盘{close:.2f}相对支撑位{level:.2f}（{dist:+.2f}%，不限制下限）'
                      f'，满足 收盘<支撑位×(1+{pct_band:g}%)={upper:.2f}，'
                      f'成交量{vol / avg_vol:.2f}倍<{m:g}倍')

    if rule_type == 'ma5_slope_gt':
        days = int(params.get('days') or 0)
        deg = float(params.get('deg') or 0)
        if days <= 0 or deg <= 0 or len(rows) < days + 5:
            return False, ''
        closes = [r.get('close') for r in rows]      # rows[0] 为最新交易日，由近到远
        if any(c is None for c in closes[:days + 5]):
            return False, ''
        mas = []                                    # ma[0] 最新，ma[days] 为 days 个交易日前
        for i in range(days + 1):
            mas.append(sum(closes[i:i + 5]) / 5.0)
        v_start, v_end = mas[days], mas[0]
        if not v_start or v_start <= 0:
            return False, ''
        angle = math.degrees(math.atan((v_end / v_start - 1) * 100 / days))
        if angle <= deg:
            return False, ''
        return True, (f'MA5近{days}个交易日斜率{angle:.2f}°>{deg:g}°'
                      f'（MA5 {v_start:.2f}→{v_end:.2f}，日均{(v_end / v_start - 1) * 100 / days:.2f}%）')

    return False, ''


def prune_old_logs(cur, keep=KEEP_TRADE_DAYS):
    """滚动清理 stock_monitor_log_t：只保留最近 keep 个交易日的记录，删除更早交易日的记录。

    返回 (删除行数, 删除的截止交易日)；表中交易日数不超过 keep 时不做删除。
    """
    cur.execute("SELECT DISTINCT trade_date FROM stock_monitor_log_t ORDER BY trade_date DESC")
    dates = [r['trade_date'] for r in cur.fetchall()]
    if len(dates) <= keep:
        return 0, None
    cutoff = dates[keep - 1]      # 第 keep 个最近的交易日（含）及之后保留
    cur.execute("DELETE FROM stock_monitor_log_t WHERE trade_date < %s", (cutoff,))
    return cur.rowcount, cutoff


def main():
    target = norm_trade_date(sys.argv[1] if len(sys.argv) > 1 else None)

    conn = get_mysql_connection()
    if not conn:
        raise SystemExit('❌ 数据库连接失败')

    triggered = 0
    scanned = 0
    try:
        with conn.cursor() as cur:
            if not target:
                cur.execute("SELECT MAX(trade_date) AS d FROM stock_daily_t")
                target = (cur.fetchone() or {}).get('d')
                if not target:
                    print('⚠️ stock_daily_t 暂无行情数据，跳过预警扫描')
                    return
            target_iso = date_iso(target)
            print(f'📅 监控预警扫描交易日：{target}')

            cur.execute("""
                SELECT id, ts_code, stock_name, rule_type, rule_content, rule_params,
                       COALESCE(created_by, '') AS account
                FROM stock_monitor_rule_t
                WHERE start_date <= %s AND end_date >= %s
                ORDER BY id
            """, (target_iso, target_iso))
            rules = cur.fetchall()
            print(f'📋 有效期内规则数：{len(rules)}')

            for rule in rules:
                scanned += 1
                try:
                    params = json.loads(rule.get('rule_params') or '{}')
                except (TypeError, ValueError):
                    params = {}
                limit = max(int(params.get('n') or 0), 0) + 1 if rule.get('rule_type') in (
                    'break_resistance', 'break_support', 'shrink_to_support',
                    'volume_surge') else 1
                if rule.get('rule_type') == 'ma5_slope_gt':   # 需要 N+5 根日线算 MA5 起止值
                    limit = max(int(params.get('days') or 0), 0) + 5
                rows = load_recent_rows(cur, rule['ts_code'], target, max(limit, 2))
                resistance, support = load_latest_levels(cur, rule['ts_code'])
                hit, detail = evaluate_rule(rule, rows, resistance, support, target)
                if not hit:
                    continue
                cur.execute("""
                    INSERT IGNORE INTO stock_monitor_log_t
                        (rule_id, account, ts_code, stock_name, trade_date, rule_type,
                         rule_content, trigger_detail)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """, (rule['id'], rule.get('account') or '', rule['ts_code'],
                      rule['stock_name'], target,
                      rule['rule_type'], rule['rule_content'], detail))
                conn.commit()
                if cur.rowcount:
                    triggered += 1
                    print(f'✅ 触发预警：{rule["stock_name"]}({rule["ts_code"]}) '
                          f'{RULE_TYPE_NAMES.get(rule["rule_type"], rule["rule_type"])} - {detail}')
                else:
                    print(f'ℹ️ 已存在预警记录（跳过）：{rule["stock_name"]}({rule["ts_code"]}) {target}')

            # 滚动清理：写入最新交易日后，删除最早交易日的预警记录，避免表无限增长
            pruned, cutoff = prune_old_logs(cur)
            conn.commit()
            if pruned:
                print(f'🧹 滚动清理：删除早于 {cutoff} 的预警记录 {pruned} 条'
                      f'（仅保留最近 {KEEP_TRADE_DAYS} 个交易日）')
    finally:
        close_connection(conn)

    print(f'🎯 扫描完成：规则 {scanned} 条，新增预警 {triggered} 条')


if __name__ == '__main__':
    main()

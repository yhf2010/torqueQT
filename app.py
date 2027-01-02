#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Flask 回测结果查询 Web 应用 (app.py)

核心功能：
  1. GET /                → 返回 pages/index.html 首页（选股策略导航）；
  2. GET /about           → 返回 pages/关于我们.html 项目介绍页；
  3. GET /backtest        → 返回 pages/策略选股结果.html 策略选股结果查询页面；
     GET /backtest_analysis → 返回 pages/策略回测.html 策略回测页面（开发中）；
  4. GET /market-overview  → 返回 pages/大盘指标概览.html 大盘指标概览页；
     GET /mri               → 返回 pages/A股大盘风险指数MRI.html；
  5. GET /cron            → 返回 pages/任务与数据监控.html 任务与数据监控页，
                            /api/cron_tasks 实时解析 cron_logs 编排日志，
                            /api/cron_log 读取单个任务明细日志；
  6. GET /api/strategies  → 返回 strategy_selected_stock_daily_t 表中所有策略名
                            （strategy 字段为逗号串，拆分为独立策略名并去重排序）；
  7. GET /api/strategies_meta → AST 扫描所有 select_*.py，返回策略中文名、
                            STRATEGY_NAME 与选股条件说明（取自模块 docstring）；
  8. GET /api/results     → 按策略名称（FIND_IN_SET 匹配逗号串）+ 日期范围
                            （trade_date，YYYYMMDD）查询回测结果，返回 JSON；
  9. GET /api/kline       → 返回个股最近 200 个交易日的前复权日K数据
                            （OHLC/成交量）及策略选中日期标记；
  10. GET /api/selected_stocks → 去重返回所有被策略选中过的股票（详情页导航兜底）；
  11. POST /api/strategies_run + GET /api/strategies_status → 选股策略手动执行与状态查询。

页面展示字段：股票代码、股票名称、交易日、策略、是否选中、10日/20日最大涨幅、10日/20日最大跌幅，
前端点击表头可按任意涨跌幅列（及交易日）升序/降序排序，空值始终排在最后。

用法：
  python app.py                       # 缺少 flask 时自动切换到项目 venv 解释器
  ${项目}/.venv/bin/python3 app.py    # 启动后浏览器访问 http://127.0.0.1:5000
"""

import ast
import glob
import gzip
import json
import math
import os
import re
import subprocess
import sys
import threading
try:
    import fcntl
except ImportError:          # Windows 无 fcntl，改用 msvcrt 文件锁
    fcntl = None
import queue
import random
import tempfile
import time
from datetime import datetime, timedelta

# 跨平台：强制本进程及所有子进程（手动任务/选股/智能分析/OCR）的 stdout/stderr
# 与文本 IO 走 UTF-8，避免 Windows 默认 GBK 导致中文日志乱码（日志文件以 utf-8 回读）。
# 必须在启动任何子进程前设置；os.execv 重入 venv 时也会继承该环境变量。
os.environ.setdefault('PYTHONIOENCODING', 'utf-8')
os.environ.setdefault('PYTHONUTF8', '1')

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.append(BASE_DIR)

# 项目虚拟环境解释器（Windows 为 .venv/Scripts/python.exe）
_VENV_PY = (os.path.join(BASE_DIR, '.venv', 'Scripts', 'python.exe')
            if os.name == 'nt' else os.path.join(BASE_DIR, '.venv', 'bin', 'python3'))


def _lock_fd(fd, unlock=False):
    """跨平台非阻塞文件锁：Unix 用 flock，Windows 用 msvcrt.locking。"""
    if fcntl:
        fcntl.flock(fd, fcntl.LOCK_UN if unlock else (fcntl.LOCK_EX | fcntl.LOCK_NB))
        return
    import msvcrt
    os.lseek(fd, 0, os.SEEK_SET)
    msvcrt.locking(fd, msvcrt.LK_UNLCK if unlock else msvcrt.LK_NBLCK, 1)
    # msvcrt.locking 成功后文件指针会前移到 1，复位到 0，避免后续写入出现前导 NUL 字节
    os.lseek(fd, 0, os.SEEK_SET)

# 系统 Python 多为 PEP 668 外部管理环境，无法直接 pip 安装 flask；
# 若当前解释器缺少 flask，则自动切换到项目 venv 的 python 重新执行本脚本。
try:
    from flask import Flask, jsonify, request, send_from_directory, session, redirect, url_for
except ModuleNotFoundError:
    if os.path.exists(_VENV_PY) and os.path.realpath(sys.executable) != os.path.realpath(_VENV_PY):
        os.execv(_VENV_PY, [_VENV_PY, os.path.abspath(__file__)] + sys.argv[1:])
    raise

from werkzeug.exceptions import HTTPException

from module_mysql_connection import get_mysql_connection, close_connection
from module_industry_tag_merge import merge_tag
from monitor_run_daily_tasks_complete import (
    parse_cron_run,
    write_run_log,
    write_manual_run_log,
    get_allowed_scripts,
    close_stale_runs,
    alive_run_id,
    cron_run_in_progress,
    CRON_LOG_DIR,
    MANUAL_LOG_DIR,
)
from module_query_manual_tasks import (
    query_manual_tasks,
    query_manual_today_summary,
)

PAGE_DIR = os.path.join(BASE_DIR, 'pages')

KLINE_DAYS = 200   # 个股详情页展示的最近交易日数量

app = Flask(__name__)
app.secret_key = 'ljjh_quant_secret_2026'
app.permanent_session_lifetime = timedelta(hours=12)   # session 有效时长 12 小时


@app.after_request
def no_cache_html(resp):
    """页面与 JSON 接口都不缓存，避免浏览器拿到旧版 HTML 或过期任务状态。"""
    ctype = resp.content_type or ''
    if ctype.startswith('text/html') or 'application/json' in ctype:
        resp.headers['Cache-Control'] = 'no-store, must-revalidate'
        resp.headers['Pragma'] = 'no-cache'
        resp.headers['Expires'] = '0'
    return resp


@app.after_request
def gzip_response(resp):
    """对较大的文本/JSON 响应做 gzip 压缩（注册在 inject_auth_script 之前，
    因此实际执行顺序在它之后，压缩的是已注入脚本的最终 HTML）。"""
    if (resp.status_code != 200 or resp.direct_passthrough
            or resp.headers.get('Content-Encoding')):
        return resp
    if 'gzip' not in (request.headers.get('Accept-Encoding') or '').lower():
        return resp
    ctype = (resp.content_type or '').lower()
    if not (ctype.startswith('text/') or ctype.startswith('application/json')
            or ctype.startswith('application/javascript')
            or ctype.startswith('image/svg+xml')):
        return resp
    data = resp.get_data()
    if len(data) < 1024:          # 小响应压缩反而增加开销
        return resp
    resp.set_data(gzip.compress(data, 6))
    resp.headers['Content-Encoding'] = 'gzip'
    resp.headers['Content-Length'] = str(len(resp.get_data()))
    resp.headers['Vary'] = 'Accept-Encoding'
    return resp


@app.after_request
def inject_auth_script(resp):
    """向所有 HTML 页面注入登录账号展示脚本（登录页除外），在导航栏右侧显示账号和退出链接。"""
    if (resp.content_type and resp.content_type.startswith('text/html')
            and request.path != '/login'):
        # send_from_directory 返回 direct_passthrough 响应，需关闭才能读取 body
        resp.direct_passthrough = False
        html = resp.get_data(as_text=True)
        if '</body>' in html:
            script = (
                '<script>(function(){'
                "fetch('/api/current_user').then(r=>r.json()).then(d=>{"
                "if(!d.account) return;"
                "var nb=document.querySelector('.navbar');"
                "if(!nb) return;"
                "var el=document.createElement('span');"
                "el.style.cssText='margin-left:auto;display:flex;align-items:center;gap:6px;"
                "color:rgba(255,255,255,.9);font-size:14px;white-space:nowrap;';"
                "el.innerHTML=d.account+' <a href=\"/logout\" style=\"color:#fff;"
                "font-size:12px;text-decoration:none;margin-left:6px;opacity:.8;\">退出</a>';"
                'nb.appendChild(el);});'
                # 导航栏「股票监控」红圈角标：当天触发的监控规则条数（为 0 时不展示）
                "var ma=document.querySelector('.navbar nav a[href=\"/monitor\"]');"
                "if(ma){ma.style.position='relative';"
                "fetch('/api/monitor/today_count').then(r=>r.json()).then(d=>{"
                "if(!d||!d.count) return;"
                "var b=document.createElement('span');"
                "b.textContent=d.count>99?'99+':d.count;"
                "b.title='今日触发监控规则 '+d.count+' 条';"
                "b.style.cssText='position:absolute;top:5px;right:0;min-width:16px;height:16px;"
                "line-height:16px;padding:0 4px;background:#e53935;color:#fff;font-size:11px;"
                "font-weight:700;border-radius:9px;text-align:center;box-sizing:border-box;"
                "box-shadow:0 1px 2px rgba(0,0,0,.35);';"
                "ma.appendChild(b);}).catch(()=>{});}"
                '})();</script>'
            )
            html = html.replace('</body>', script + '</body>')
            resp.set_data(html)
    return resp


@app.errorhandler(Exception)
def handle_uncaught_exception(exc):
    """兜底异常处理：/api/* 统一返回 JSON，避免前端拿到 HTML 错误页导致 resp.json() 解析失败。

    HTTPException（404/405 等）保持原有响应；其余未捕获异常记录 trace_id 便于查日志。
    """
    if isinstance(exc, HTTPException):
        return exc
    trace_id = '%08x' % random.getrandbits(32)
    app.logger.error('未捕获异常 trace_id=%s path=%s: %s',
                     trace_id, request.path, exc, exc_info=True)
    if request.path.startswith('/api/'):
        return jsonify({'error': '服务内部错误：%s' % type(exc).__name__,
                        'detail': str(exc)[:200],
                        'trace_id': trace_id}), 500
    return ('<h3>服务内部错误</h3><p>错误编号：%s，请到服务端日志中检索该编号。</p>'
            % trace_id), 500


# 不需要登录的公开路径
PUBLIC_PATHS = {'/', '/index.html', '/login', '/logout',
                '/api/current_user', '/favicon.ico'}


@app.before_request
def require_login():
    """全局登录拦截：除公开路径外，所有请求都需要登录，session 超时（12小时）需重新登录。"""
    path = request.path
    if path in PUBLIC_PATHS or path.startswith('/static/'):
        return None
    account = session.get('account')
    login_time = session.get('login_time')
    if account and login_time:
        try:
            elapsed = datetime.now() - datetime.fromisoformat(login_time)
            if elapsed > timedelta(hours=12):
                session.clear()
                if path.startswith('/api/'):
                    return jsonify({'error': '登录已超时，请重新登录', 'need_login': True}), 401
                return redirect(url_for('login_page', next=request.url))
            return None   # 已登录且未超时
        except (ValueError, TypeError):
            session.clear()
    # 未登录
    if path.startswith('/api/'):
        return jsonify({'error': '请先登录', 'need_login': True}), 401
    return redirect(url_for('login_page', next=request.url))


def query_db(sql, params=None):
    """执行查询并返回结果列表；连接失败返回 None。"""
    conn = get_mysql_connection()
    if not conn:
        return None
    try:
        with conn.cursor() as cursor:
            cursor.execute(sql, params or ())
            return cursor.fetchall()
    finally:
        close_connection(conn)


def execute_db(sql, params=None):
    """执行写操作（INSERT/UPDATE/DELETE）并提交；失败返回 False。"""
    conn = get_mysql_connection()
    if not conn:
        return False
    try:
        with conn.cursor() as cursor:
            cursor.execute(sql, params or ())
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        return False
    finally:
        close_connection(conn)


@app.route('/login', methods=['GET', 'POST'])
def login_page():
    """功能：登录页面：GET 返回登录页，POST 验证账号密码并设置 session。

    方法：GET / POST
    参数：query/body 参数 account、password
    返回：HTML 页面 pages/登录.html；JSON {ok, error}"""
    if request.method == 'GET':
        return send_from_directory(PAGE_DIR, '登录.html')
    data = request.get_json(silent=True) or {}
    account = (data.get('account') or '').strip()
    password = data.get('password') or ''
    from calc_user_login import verify_user, update_login_status
    result = verify_user(account, password)
    if result.get('ok'):
        session.permanent = True
        session['account'] = result['account']
        session['login_time'] = datetime.now().isoformat()
        update_login_status(result['account'], online=True)
        return jsonify({'ok': True})
    return jsonify({'ok': False, 'error': result.get('error', '登录失败')}), 401


@app.route('/logout')
def logout():
    """功能：退出登录：清除 session 并重定向到登录页。

    方法：GET
    参数：无
    返回：302 重定向到登录页 '/login'"""
    account = session.get('account')
    if account:
        from calc_user_login import update_login_status
        update_login_status(account, online=False)
    session.clear()
    return redirect(url_for('login_page'))


@app.route('/api/current_user')
def api_current_user():
    """功能：返回当前登录账号（供前端导航栏展示）。

    方法：GET
    参数：无
    返回：JSON {account}"""
    account = session.get('account')
    return jsonify({'account': account})


@app.route('/favicon.ico')
def favicon():
    """功能：浏览器标签页小图标（默认从站点根路径请求 ico）。

    方法：GET
    参数：无
    返回：静态文件 static/favicon.ico（image/x-icon）"""
    return send_from_directory(os.path.join(app.root_path, 'static'),
                               'favicon.ico', mimetype='image/x-icon')


@app.route('/')
def index():
    """功能：首页：股市箴言转盘（免登录）。

    方法：GET
    参数：无
    返回：HTML 页面 pages/index.html"""
    return send_from_directory(PAGE_DIR, 'index.html')


@app.route('/strategy')
def strategy_page():
    """功能：选股策略页：策略列表+手风琴详情（需登录）。

    方法：GET
    参数：无
    返回：HTML 页面 pages/选股策略.html"""
    return send_from_directory(PAGE_DIR, '选股策略.html')


@app.route('/about')
def about_page():
    """功能：关于我们：项目介绍页面。

    方法：GET
    参数：无
    返回：HTML 页面 pages/关于我们.html"""
    return send_from_directory(PAGE_DIR, '关于我们.html')


@app.route('/etf')
def etf_page():
    """功能：ETF 专区：展示全市场 ETF 基础信息与最新日线行情。

    方法：GET
    参数：无
    返回：HTML 页面 pages/ETF专区.html"""
    return send_from_directory(PAGE_DIR, 'ETF专区.html')


@app.route('/notes')
def notes_page():
    """功能：学习天地：展示股市投资经验笔记。

    方法：GET
    参数：无
    返回：HTML 页面 pages/股市投资经验笔记.html"""
    return send_from_directory(PAGE_DIR, '股市投资经验笔记.html')


@app.route('/api/etf_data')
def api_etf_data():
    """功能：返回 ETF 基础信息 + 最新交易日日线行情，支持按交易所/分类/管理人/名称筛选。

    方法：GET
    参数：query/body 参数 exchange、keyword、manager、category1、category2
    返回：JSON {error, trade_date, count, etfs}

    查询参数：
          exchange ：交易所筛选（SH / SZ / 空为全部）
          category1：一级分类（etf_basic_t.category_level_1）
          category2：二级分类（etf_basic_t.category_level_2）
          manager  ：管理人名称模糊搜索
          keyword  ：ETF 简称/跟踪指数名模糊搜索
        响应：
          {trade_date, count, etfs: [{ts_code, csname, index_name, mgr_name,
                                      list_date, etf_type, category_level_1,
                                      category_level_2, close, pct_chg,
                                      vol, amount, pre_close, change}]}
          列表按最新交易日成交量（vol）从高到低排序。"""
    exchange = (request.args.get('exchange') or '').strip().upper()
    keyword = (request.args.get('keyword') or '').strip()
    manager = (request.args.get('manager') or '').strip()
    category1 = (request.args.get('category1') or '').strip()
    category2 = (request.args.get('category2') or '').strip()

    conn = get_mysql_connection()
    if not conn:
        return jsonify({'error': '数据库连接失败'}), 503
    try:
        with conn.cursor() as cur:
            # 最新交易日
            cur.execute("SELECT MAX(trade_date) AS d FROM etf_daily_t")
            row = cur.fetchone() or {}
            trade_date = row.get('d')
            if not trade_date:
                return jsonify({'trade_date': None, 'count': 0, 'etfs': []})

            # 联表查询基础信息 + 最新日线
            sql = """
                SELECT b.ts_code, b.csname, b.cname, b.index_code, b.index_name,
                       b.list_date, b.exchange, b.mgr_name, b.mgt_fee, b.etf_type,
                       b.category_level_1, b.category_level_2,
                       d.pre_close, d.open, d.high, d.low, d.close,
                       d.`change`, d.pct_chg, d.vol, d.amount
                FROM etf_basic_t b
                LEFT JOIN etf_daily_t d
                  ON b.ts_code = d.ts_code AND d.trade_date = %s
                WHERE 1=1
            """
            params = [trade_date]
            if exchange:
                sql += " AND b.exchange = %s"
                params.append(exchange)
            if category1:
                sql += " AND b.category_level_1 = %s"
                params.append(category1)
            if category2:
                sql += " AND b.category_level_2 = %s"
                params.append(category2)
            if keyword:
                sql += " AND (b.csname LIKE %s OR b.cname LIKE %s OR b.index_name LIKE %s)"
                kw = f'%{keyword}%'
                params += [kw, kw, kw]
            if manager:
                sql += " AND b.mgr_name LIKE %s"
                params.append(f'%{manager}%')
            sql += " ORDER BY (d.vol IS NULL) ASC, d.vol DESC"
            cur.execute(sql, params)
            rows = cur.fetchall() or []
            # amount/vol 字段 DECIMAL → float
            for r in rows:
                for k in ('pre_close', 'open', 'high', 'low', 'close', 'change',
                          'pct_chg', 'vol', 'amount', 'mgt_fee'):
                    if r.get(k) is not None:
                        r[k] = float(r[k])
            return jsonify({'trade_date': trade_date, 'count': len(rows), 'etfs': rows})
    except Exception as e:
        return jsonify({'error': str(e)}), 500
    finally:
        close_connection(conn)


@app.route('/api/etf_categories')
def api_etf_categories():
    """功能：返回 ETF 一级/二级分类及数量，供 ETF 专区筛选框使用。

    方法：GET
    参数：无
    返回：JSON {levels, error}

    响应：{levels: [{name, count, children: [{name, count}]}]}，按数量降序。"""
    rows = query_db("""
        SELECT category_level_1 AS l1, category_level_2 AS l2, COUNT(*) AS cnt
        FROM etf_basic_t
        WHERE category_level_1 IS NOT NULL AND category_level_1 != ''
        GROUP BY category_level_1, category_level_2
        ORDER BY l1, cnt DESC
    """)
    if rows is None:
        return jsonify({'error': '数据库连接失败'}), 503
    levels = {}
    for r in rows:
        l1 = r['l1']
        item = levels.setdefault(l1, {'name': l1, 'count': 0, 'children': []})
        item['count'] += r['cnt']
        if r.get('l2'):
            item['children'].append({'name': r['l2'], 'count': r['cnt']})
    data = sorted(levels.values(), key=lambda x: -x['count'])
    return jsonify({'levels': data})


@app.route('/api/etf_kline')
def api_etf_kline():
    """功能：返回 ETF 最近 400 个交易日的日K数据（etf_daily_t），用于 ETF 专区 K 线浮层。

    方法：GET
    参数：query/body 参数 code
    返回：JSON {ts_code, stock_name, klines, vols, amounts, marks, basic, error}"""
    code = (request.args.get('code') or '').strip().upper()
    if not code:
        return jsonify({'error': '缺少 code 参数'}), 400
    rows = query_db("""
        SELECT trade_date, open, high, low, close, pre_close, pct_chg, vol, amount
        FROM (
            SELECT trade_date, open, high, low, close, pre_close, pct_chg, vol, amount
            FROM etf_daily_t
            WHERE ts_code = %s
            ORDER BY trade_date DESC
            LIMIT 400
        ) t ORDER BY trade_date
    """, (code,))
    if rows is None:
        return jsonify({'error': '数据库连接失败'}), 500
    if not rows:
        return jsonify({'error': f'未找到 {code} 的ETF行情数据'}), 404

    name_rows = query_db("SELECT csname FROM etf_basic_t WHERE ts_code = %s", (code,))
    etf_name = name_rows[0]['csname'] if name_rows else None

    klines, vols, amounts = [], [], []
    for r in rows:
        klines.append({
            'date': _fmt_date(r['trade_date']),
            # ECharts 蜡烛图约定：[open, close, low, high]
            'ohlc': [float(r['open']), float(r['close']), float(r['low']), float(r['high'])],
            'pct_chg': float(r['pct_chg']) if r['pct_chg'] is not None else None,
        })
        vols.append(float(r['vol']) if r['vol'] is not None else None)
        amounts.append(float(r['amount']) if r['amount'] is not None else None)
    return jsonify({
        'ts_code': code,
        'stock_name': etf_name,
        'klines': klines,
        'vols': vols,
        'amounts': amounts,
        'marks': [],
        'basic': None,
    })


@app.route('/api/etf_managers')
def api_etf_managers():
    """功能：返回 ETF 管理人去重列表（按旗下 ETF 数量降序），供筛选框下拉提示。

    方法：GET
    参数：无
    返回：JSON {error, managers}"""
    conn = get_mysql_connection()
    if not conn:
        return jsonify({'error': '数据库连接失败'}), 503
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT mgr_name AS name, COUNT(*) AS cnt
                FROM etf_basic_t
                WHERE mgr_name IS NOT NULL AND mgr_name != ''
                GROUP BY mgr_name ORDER BY cnt DESC, name ASC
            """)
            rows = cur.fetchall() or []
            return jsonify({'managers': rows})
    except Exception as e:
        return jsonify({'error': str(e)}), 500
    finally:
        close_connection(conn)


@app.route('/public-fund')
def public_fund_page():
    """功能：基金和ETF专区二级页面：展示公募基金基础信息与最新报告期持仓汇总。

    方法：GET
    参数：无
    返回：HTML 页面 pages/公募基金.html"""
    return send_from_directory(PAGE_DIR, '公募基金.html')


def _like_escape(text):
    """转义 LIKE 通配符，避免用户输入的 % / _ 被当成通配符（ESCAPE 用默认反斜杠）。"""
    return (text.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_'))


@app.route('/api/public_fund_data')
def api_public_fund_data():
    """功能：返回公募基金基础信息 + 最新报告期持仓汇总，支持按类型/管理人/状态/关键字筛选。

    方法：GET
    参数：query 参数 keyword、fund_type、manager、status、period、page、page_size
    返回：JSON {error, period, total, page, page_size, funds}

    查询参数：
          keyword  ：基金代码/名称模糊搜索
          fund_type：基金类型（public_fund_basic_t.fund_type）
          manager  ：基金管理人模糊搜索
          status   ：存续状态（L 存续 / D 摘牌 / 空为全部，默认 L）
          period   ：报告期（默认 public_fund_stock_t 最新报告期）
          page     ：页码，从 1 开始（默认 1）
          page_size：每页条数（默认 20，最大 200）
        响应：
          {period, total, page, page_size, funds: [{ts_code, name, management,
                                   custodian, fund_type, invest_type, found_date,
                                   list_date, status, issue_amount, m_fee, c_fee,
                                   hold_cnt, hold_mkv_yi, share_yi, share_date}]}
          列表按报告期持仓市值（hold_mkv_yi）从高到低排序；
          share_yi 为该基金最新份额（亿份，来自 public_fund_share_t），share_date 为对应日期。"""
    keyword = (request.args.get('keyword') or '').strip()
    fund_type = (request.args.get('fund_type') or '').strip()
    manager = (request.args.get('manager') or '').strip()
    status = request.args.get('status')
    status = 'L' if status is None else status.strip().upper()
    period = (request.args.get('period') or '').strip()
    try:
        page = max(1, int(request.args.get('page') or 1))
    except ValueError:
        page = 1
    try:
        page_size = min(200, max(1, int(request.args.get('page_size') or 20)))
    except ValueError:
        page_size = 20

    conn = get_mysql_connection()
    if not conn:
        return jsonify({'error': '数据库连接失败'}), 503
    try:
        with conn.cursor() as cur:
            if not period:
                cur.execute("SELECT MAX(end_date) AS d FROM public_fund_stock_t")
                row = cur.fetchone() or {}
                period = row.get('d')
            if not period:
                return jsonify({'period': None, 'total': 0, 'page': page,
                                'page_size': page_size, 'funds': []})

            # 只保留持仓汇总派生表（用于排序/展示持仓市值），份额改为取到本页 20 只后再查：
            # 原来把 public_fund_share_t 全表 "按基金取最新一期" 的派生表也 JOIN 进来，
            # 每次请求都要多扫 3 万行并自连接，而实际只用得到当页 20 条。
            from_sql = """
                FROM public_fund_basic_t b
                LEFT JOIN (
                    SELECT fund_code, COUNT(*) AS hold_cnt, SUM(mkv) AS hold_mkv
                    FROM public_fund_stock_t FORCE INDEX (idx_end_fund)
                    WHERE end_date = %s
                    GROUP BY fund_code
                ) h ON b.ts_code = h.fund_code
                WHERE 1=1
            """
            # 两个 LEFT JOIN 均为 1:1（fund_code 唯一、基金份额按 ts_code 唯一），
            # 所以总数可以直接在主表上统计，不必跑带派生表的整段 JOIN
            count_sql = "SELECT COUNT(*) AS n FROM public_fund_basic_t b WHERE 1=1"
            count_params = []
            where_sql = ''
            if status:
                where_sql += " AND b.status = %s"
                count_params.append(status)
            if fund_type:
                where_sql += " AND b.fund_type = %s"
                count_params.append(fund_type)
            if keyword:
                where_sql += " AND (b.ts_code LIKE %s OR b.name LIKE %s)"
                kw = '%' + _like_escape(keyword) + '%'
                count_params += [kw, kw]
            if manager:
                where_sql += " AND b.management LIKE %s"
                count_params.append('%' + _like_escape(manager) + '%')

            cur.execute(count_sql + where_sql, count_params)
            total = int((cur.fetchone() or {}).get('n') or 0)

            sql = """
                SELECT b.ts_code, b.name, b.management, b.custodian, b.fund_type,
                       b.invest_type, b.found_date, b.list_date, b.status,
                       b.issue_amount, b.m_fee, b.c_fee,
                       h.hold_cnt, h.hold_mkv
            """ + from_sql + where_sql + """
                ORDER BY (h.hold_mkv IS NULL) ASC, h.hold_mkv DESC, b.ts_code ASC
                LIMIT %s OFFSET %s
            """
            cur.execute(sql, [period] + count_params + [page_size, (page - 1) * page_size])
            rows = cur.fetchall() or []

            # 本页基金的份额：按主键前缀 (ts_code, trade_date) 倒序取每个代码第一条即最新一期
            share_map = {}
            codes = [r['ts_code'] for r in rows if r.get('ts_code')]
            if codes:
                cur.execute(
                    "SELECT ts_code, trade_date, fd_share FROM public_fund_share_t "
                    "WHERE ts_code IN (%s) ORDER BY ts_code, trade_date DESC"
                    % ','.join(['%s'] * len(codes)), codes)
                for sr in cur.fetchall() or []:
                    share_map.setdefault(sr['ts_code'], sr)

            for r in rows:
                for k in ('issue_amount', 'm_fee', 'c_fee'):
                    if r.get(k) is not None:
                        r[k] = float(r[k])
                r['hold_cnt'] = int(r['hold_cnt']) if r.get('hold_cnt') is not None else None
                r['hold_mkv_yi'] = (round(float(r['hold_mkv']) / 1e8, 2)
                                    if r.get('hold_mkv') is not None else None)
                r.pop('hold_mkv', None)
                sr = share_map.get(r['ts_code']) or {}
                r['share_date'] = sr.get('trade_date')
                fd_share = sr.get('fd_share')
                # fd_share 单位万份 → 亿份
                r['share_yi'] = (round(float(fd_share) / 1e4, 4)
                                 if fd_share is not None else None)
            return jsonify({'period': period, 'total': total, 'page': page,
                            'page_size': page_size, 'funds': rows})
    except Exception as e:
        return jsonify({'error': str(e)}), 500
    finally:
        close_connection(conn)


@app.route('/api/public_fund_filters')
def api_public_fund_filters():
    """功能：返回公募基金类型、管理人、报告期列表，供公募基金页筛选框使用。

    方法：GET
    参数：无
    返回：JSON {error, fund_types, managers, periods}"""
    conn = get_mysql_connection()
    if not conn:
        return jsonify({'error': '数据库连接失败'}), 503
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT fund_type AS name, COUNT(*) AS cnt
                FROM public_fund_basic_t
                WHERE fund_type IS NOT NULL AND fund_type != ''
                GROUP BY fund_type ORDER BY cnt DESC, name ASC
            """)
            fund_types = cur.fetchall() or []
            cur.execute("""
                SELECT management AS name, COUNT(*) AS cnt
                FROM public_fund_basic_t
                WHERE management IS NOT NULL AND management != ''
                GROUP BY management ORDER BY cnt DESC, name ASC
            """)
            managers = cur.fetchall() or []
            cur.execute("""
                SELECT DISTINCT end_date FROM public_fund_stock_t
                ORDER BY end_date DESC LIMIT 12
            """)
            periods = [r['end_date'] for r in (cur.fetchall() or [])]
            return jsonify({'fund_types': fund_types, 'managers': managers,
                            'periods': periods})
    except Exception as e:
        return jsonify({'error': str(e)}), 500
    finally:
        close_connection(conn)


@app.route('/institution-holding')
def institution_holding_page():
    """功能：基金和ETF专区二级页面：展示个股被公募基金持仓的汇总情况。

    方法：GET
    参数：无
    返回：HTML 页面 pages/机构持仓.html"""
    return send_from_directory(PAGE_DIR, '机构持仓.html')


@app.route('/api/public_fund_stock_data')
def api_public_fund_stock_data():
    """功能：按股票维度汇总某报告期被公募基金持仓的情况，供机构持仓页使用。

    方法：GET
    参数：query 参数 period、keyword、sort、order、page、page_size
    返回：JSON {error, period, total, page, page_size, stocks}

    查询参数：
          period   ：报告期（默认 public_fund_stock_t 最新报告期）
          keyword  ：股票代码/名称模糊搜索
          sort     ：排序列 ratio（占流通股本合计，默认）/ fund_cnt（持仓基金数）
                     / mkv（持股总市值）/ circ_mv（股票流通市值）
          order    ：排序方向 asc / desc（默认 desc）
          page     ：页码，从 1 开始（默认 1）
          page_size：每页条数（默认 20，最大 200）
        响应：
          {period, total, page, page_size,
           stocks: [{symbol, stock_name, industry, fund_cnt, total_mkv_yi,
                     circ_mv_yi, float_ratio_sum}]}
          total_mkv_yi 为各基金持股市值合计（亿元）；circ_mv_yi 为该股流通市值
          （亿元，取报告期末最近交易日口径）；float_ratio_sum 为各基金占流通股本比例之和（%）。"""
    keyword = (request.args.get('keyword') or '').strip()
    period = (request.args.get('period') or '').strip()
    sort = (request.args.get('sort') or 'ratio').strip().lower()
    asc = (request.args.get('order') or 'desc').strip().lower() == 'asc'
    try:
        page = max(1, int(request.args.get('page') or 1))
    except ValueError:
        page = 1
    try:
        page_size = min(200, max(1, int(request.args.get('page_size') or 20)))
    except ValueError:
        page_size = 20

    # 排序列白名单：ratio 占流通股本合计（默认）、fund_cnt 持仓基金数、
    # mkv 持股总市值、circ_mv 股票流通市值
    sort_key = {
        'ratio': 'float_ratio_sum',
        'fund_cnt': 'fund_cnt',
        'mkv': 'total_mkv_yi',
        'circ_mv': 'circ_mv_yi',
    }.get(sort, 'float_ratio_sum')

    try:
        if not period:
            r = query_db("SELECT MAX(end_date) AS d FROM public_fund_stock_t")
            period = (r[0]['d'] if r else None)
            if not period:
                return jsonify({'period': None, 'total': 0, 'page': page,
                                'page_size': page_size, 'stocks': []})
        rows = _load_holding_rows(period)
    except Exception as e:
        return jsonify({'error': str(e)}), 500

    if keyword:
        kw = keyword.lower()
        rows = [r for r in rows
                if kw in (r.get('symbol') or '').lower()
                or kw in (r.get('stock_name') or '').lower()]

    # 空值统一排在最后：非空按选定列排序，空值按持仓市值降序垫底
    valid = [r for r in rows if r.get(sort_key) is not None]
    blanks = [r for r in rows if r.get(sort_key) is None]
    valid.sort(key=lambda r: (r[sort_key], r.get('total_mkv_yi') or 0), reverse=not asc)
    blanks.sort(key=lambda r: r.get('total_mkv_yi') or 0, reverse=True)
    rows = valid + blanks

    total = len(rows)
    start = (page - 1) * page_size
    return jsonify({'period': period, 'total': total, 'page': page,
                    'page_size': page_size,
                    'stocks': rows[start:start + page_size]})


# 机构持仓聚合结果缓存：单报告期约 3100 只股票，聚合查询约 0.3 秒，
# 排序/分页改在内存完成，避免每次点击排序都重新聚合（TTL 10 分钟）
_HOLDING_CACHE = {}
_HOLDING_CACHE_TTL = 600


def _load_holding_rows(period):
    """按股票维度聚合某报告期的公募基金持仓（带内存缓存），返回股票列表。

    性能：持仓明细约 20 万行，先只在该表上按 symbol 聚合（走覆盖索引 idx_end_symbol），
    再用两条小查询把股票名称/行业/流通市值取到内存里合并。
    不能写成 JOIN 后再 GROUP BY：stock_daily_basic_info_t 是 utf8mb4_0900_ai_ci、
    public_fund_stock_t 是 utf8mb4_unicode_ci，比较时必须 COLLATE 改写列，
    索引失效后退化成逐行扫描，实测会从 0.3 秒劣化到 4.6 秒。
    """
    now = time.time()
    hit = _HOLDING_CACHE.get(period)
    if hit and now - hit[0] < _HOLDING_CACHE_TTL:
        return hit[1]

    mv_row = query_db("SELECT MAX(trade_date) AS d FROM stock_daily_basic_info_t "
                      "WHERE trade_date <= %s", (period,))
    mv_date = ((mv_row[0]['d'] if mv_row else None) or period)
    # 剔除港股（symbol 以 .HK 结尾）：港股没有 A 股行业映射，会整块落进饼图「未分类」，
    # 这部分持仓也不属于 A 股个股统计口径
    agg_rows = query_db("""
        SELECT symbol,
               COUNT(*) AS fund_cnt,
               SUM(mkv) AS total_mkv,
               SUM(stk_float_ratio) AS float_ratio_sum
        FROM public_fund_stock_t FORCE INDEX (idx_end_symbol)
        WHERE end_date = %s
          AND RIGHT(symbol, 2) <> 'HK'
        GROUP BY symbol
    """, (period,))
    # query_db 在连接失败时返回 None：不能当成“无持仓”返回并缓存，否则故障期间页面显示 0 条
    if agg_rows is None:
        raise RuntimeError('查询公募基金持仓聚合失败（数据库连接异常）')

    info_rows = query_db("SELECT ts_code, stock_name, industry FROM stock_info_t") or []
    info_map = {r['ts_code']: r for r in info_rows}
    mv_rows = query_db("SELECT ts_code, circ_mv FROM stock_daily_basic_info_t "
                       "WHERE trade_date = %s", (mv_date,)) or []
    mv_map = {r['ts_code']: r['circ_mv'] for r in mv_rows}

    rows = []
    for r in agg_rows:
        symbol = r['symbol']
        info = info_map.get(symbol) or {}
        circ_mv_val = mv_map.get(symbol)
        total_mkv = r.get('total_mkv')
        float_ratio_sum = r.get('float_ratio_sum')
        rows.append({
            'symbol': symbol,
            'stock_name': info.get('stock_name'),
            'industry': info.get('industry'),
            'fund_cnt': int(r.get('fund_cnt') or 0),
            'total_mkv_yi': (round(float(total_mkv) / 1e8, 2)
                             if total_mkv is not None else None),
            # 流通市值 stock_daily_basic_info_t.circ_mv 单位万元 → 亿元
            'circ_mv_yi': (round(float(circ_mv_val) / 1e4, 2)
                           if circ_mv_val is not None else None),
            'float_ratio_sum': (round(float(float_ratio_sum), 2)
                                if float_ratio_sum is not None else None),
        })
    _HOLDING_CACHE[period] = (now, rows)
    return rows


# 基金重仓名单缓存：最新报告期公募基金持仓占流通股本合计超过阈值的股票（TTL 10 分钟）
# 供 K 线行业标签栏补【基金重仓】标签使用；直接按 symbol 聚合，避免拉全量持仓明细
FUND_HEAVY_RATIO = 25.0
_FUND_HEAVY_CACHE = {'ts': 0.0, 'codes': frozenset()}
_FUND_HEAVY_TTL = 600


def _fund_heavy_codes():
    """功能：返回最新报告期公募基金持仓占流通股本合计 > FUND_HEAVY_RATIO 的股票代码集合。

    方法：public_fund_stock_t 按 symbol 分组求 SUM(stk_float_ratio)，结果缓存 10 分钟。
    返回：set[str]，如 {'300308.SZ', ...}；查询异常时返回空集合（不影响 K 线主流程）。"""
    now = time.time()
    if now - _FUND_HEAVY_CACHE['ts'] < _FUND_HEAVY_TTL:
        return _FUND_HEAVY_CACHE['codes']
    codes = set()
    try:
        r = query_db("SELECT MAX(end_date) AS d FROM public_fund_stock_t")
        period = (r[0]['d'] if r else None)
        if period:
            rows = query_db(
                "SELECT symbol FROM public_fund_stock_t FORCE INDEX (idx_end_symbol) "
                "WHERE end_date = %s "
                "GROUP BY symbol HAVING SUM(stk_float_ratio) > %s",
                (period, FUND_HEAVY_RATIO)) or []
            codes = {row['symbol'] for row in rows if row.get('symbol')}
    except Exception:
        codes = set()
    _FUND_HEAVY_CACHE.update({'ts': now, 'codes': codes})
    return codes


@app.route('/api/public_fund_industry_share')
def api_public_fund_industry_share():
    """功能：按行业汇总某报告期公募基金持股市值，供机构持仓页饼图使用。

    方法：GET
    参数：query 参数 period、top
          period：报告期（默认 public_fund_stock_t 最新报告期）
          top   ：饼图展示的行业数量（默认 12，范围 3~30，其余合并为“其他”）
    返回：JSON {error, period, total_mkv_yi, items}
          items: [{industry, mkv_yi, ratio}]，按持股市值降序；
          mkv_yi 为各行业持股市值合计（亿元），ratio 为占全部持仓市值比例（%）。
    说明：复用 _load_holding_rows 的聚合结果（内存缓存 10 分钟），仅在内存中按行业累加。"""
    period = (request.args.get('period') or '').strip()
    try:
        top = min(30, max(3, int(request.args.get('top') or 12)))
    except ValueError:
        top = 12

    try:
        if not period:
            r = query_db("SELECT MAX(end_date) AS d FROM public_fund_stock_t")
            period = (r[0]['d'] if r else None)
            if not period:
                return jsonify({'period': None, 'total_mkv_yi': 0, 'items': []})
        rows = _load_holding_rows(period)
    except Exception as e:
        return jsonify({'error': str(e)}), 500

    agg = {}
    for r in rows:
        ind = (r.get('industry') or '').strip()
        if not ind or ind in ('-', '--'):   # 个股行业缺失（含占位符 --）统一归入未分类
            ind = '未分类'
        agg[ind] = agg.get(ind, 0.0) + (r.get('total_mkv_yi') or 0.0)

    total = round(sum(agg.values()), 2)
    ordered = sorted(agg.items(), key=lambda kv: kv[1], reverse=True)
    head, tail = ordered[:top], ordered[top:]

    def _ratio(v):
        return round(v / total * 100, 2) if total else 0

    items = [{'industry': k, 'mkv_yi': round(v, 2), 'ratio': _ratio(v)} for k, v in head]
    if tail:
        rest = sum(v for _, v in tail)
        items.append({'industry': '其他(%d个行业)' % len(tail),
                      'mkv_yi': round(rest, 2), 'ratio': _ratio(rest)})
    return jsonify({'period': period, 'total_mkv_yi': total, 'items': items})


@app.route('/backtest')
def backtest_page():
    """功能：策略选股结果查询页面。

    方法：GET
    参数：无
    返回：HTML 页面 pages/策略选股结果.html"""
    return send_from_directory(PAGE_DIR, '策略选股结果.html')


@app.route('/backtest_analysis')
def backtest_analysis_page():
    """功能：策略回测页面（开发中）。

    方法：GET
    参数：无
    返回：HTML 页面 pages/策略回测.html"""
    return send_from_directory(PAGE_DIR, '策略回测.html')


@app.route('/my_stocks')
def my_stocks_page():
    """功能：我的股票池页面。

    方法：GET
    参数：无
    返回：HTML 页面 pages/我的股票池.html"""
    return send_from_directory(PAGE_DIR, '我的股票池.html')


@app.route('/strategy_analysis')
def strategy_analysis_page():
    """功能：策略结果分析页面（各策略 10 日平均涨幅柱状图）。

    方法：GET
    参数：无
    返回：HTML 页面 pages/策略结果分析.html"""
    return send_from_directory(PAGE_DIR, '策略结果分析.html')


@app.route('/api/my_stocks')
def api_my_stocks():
    """功能：查询用户股票池中所有股票的区间收益指标。

    方法：GET
    参数：无
    返回：JSON {error}；JSON（结构见实现说明）

    仅做请求转发与响应，业务逻辑由 calc_my_stock.get_account_stocks() 封装。"""
    account = (session.get('account') or '').strip()
    if not account:
        return jsonify({'error': '未登录'}), 401

    from calc_my_stock import get_account_stocks
    result = get_account_stocks(account)

    if 'error' in result:
        return jsonify(result), 500
    return jsonify(result)


@app.route('/api/my_stocks/check')
def api_my_stocks_check():
    """功能：检查股票是否已在当前账号的股票池中（K线浮层初始化按钮状态用）。

    方法：GET
    参数：query/body 参数 ts_code
    返回：JSON {ok, in_pool}"""
    account = (session.get('account') or '').strip()
    ts_code = (request.args.get('ts_code') or '').strip().upper()
    if not account or not ts_code:
        return jsonify({'ok': True, 'in_pool': False})
    rows = query_db("SELECT 1 AS n FROM my_stock_t WHERE account=%s AND ts_code=%s LIMIT 1",
                    (account, ts_code))
    return jsonify({'ok': True, 'in_pool': bool(rows)})


@app.route('/api/my_stocks/add', methods=['POST'])
def api_my_stocks_add():
    """功能：批量将股票加入用户股票池。

    方法：POST
    参数：query/body 参数 stocks
    返回：JSON {error}；JSON（结构见实现说明）

    仅做请求转发与响应，业务逻辑由 calc_my_stock.add_to_my_stocks() 封装。
    请求体：{account: 'luckboy', stocks: [{ts_code, stock_name, selected_date, strategy_name}, ...]}"""
    data = request.get_json(silent=True) or {}
    account = (session.get('account') or '').strip()
    if not account:
        return jsonify({'error': '未登录'}), 401
    stocks = data.get('stocks') or []

    from calc_my_stock import add_to_my_stocks
    result = add_to_my_stocks(account, stocks)

    if 'error' in result:
        return jsonify(result), 500
    return jsonify(result)


@app.route('/api/my_stocks/remove', methods=['POST'])
def api_my_stocks_remove():
    """功能：从用户股票池移除股票。仅做请求转发与响应。

    方法：POST
    参数：query/body 参数 ts_codes
    返回：JSON {error}；JSON（结构见实现说明）

    请求体：{ts_codes: [ts_code, ...]}（account 取当前登录 session）"""
    data = request.get_json(silent=True) or {}
    account = (session.get('account') or '').strip()
    if not account:
        return jsonify({'error': '未登录'}), 401
    ts_codes = data.get('ts_codes') or []

    from calc_my_stock import remove_from_my_stocks
    result = remove_from_my_stocks(account, ts_codes)

    if 'error' in result:
        return jsonify(result), 500
    return jsonify(result)


@app.route('/api/my_stocks/top', methods=['POST'])
def api_my_stocks_top():
    """功能：将股票池中的某只股票置顶/取消置顶（置顶行始终排在列表第一行，可多只，按置顶时间倒序）。

    方法：POST
    参数：body 参数 ts_code、pinned（True 置顶 / False 取消置顶，默认 True）
    返回：JSON {ok, ts_code, pinned, top_time} / {error}

    仅做请求转发与响应，业务逻辑由 calc_my_stock.set_top_stock() 封装。
    请求体：{ts_code: '600000.SH', pinned: true}（account 取当前登录 session）"""
    data = request.get_json(silent=True) or {}
    account = (session.get('account') or '').strip()
    if not account:
        return jsonify({'error': '未登录'}), 401
    ts_code = data.get('ts_code') or ''
    pinned = data.get('pinned', True)

    from calc_my_stock import set_top_stock
    result = set_top_stock(account, ts_code, bool(pinned))

    if 'error' in result:
        return jsonify(result), 500
    return jsonify(result)


@app.route('/api/my_stocks/tag', methods=['POST'])
def api_my_stocks_tag():
    """功能：设置或清空当前账号股票池中某只股票的标签。

    方法：POST
    参数：body 参数 ts_code、tag（短线波段/中线观察/长线慢买，空字符串表示清空）
    返回：JSON {ok, ts_code, tag} / {error}

    仅做请求转发与响应，业务逻辑由 calc_my_stock.set_stock_tag() 封装。
    请求体：{ts_code: '600000.SH', tag: '短线波段'}（account 取当前登录 session）"""
    data = request.get_json(silent=True) or {}
    account = (session.get('account') or '').strip()
    if not account:
        return jsonify({'error': '未登录'}), 401

    from calc_my_stock import set_stock_tag
    result = set_stock_tag(account, data.get('ts_code'), data.get('tag') or '')
    if 'error' in result:
        return jsonify(result), 500
    return jsonify(result)


@app.route('/stock')
def stock_detail():
    """功能：返回 pages/ 下的个股K线详情页（股票代码由 ?code= 提供，前端解析）。

    方法：GET
    参数：无
    返回：HTML 页面 pages/个股详情.html"""
    return send_from_directory(PAGE_DIR, '个股详情.html')


@app.route('/stock-detail')
def stock_detail_page():
    """功能：个股数据详情页：展示单只股票某交易日的完整字段快照。

    方法：GET
    参数：无
    返回：HTML 页面 pages/个股数据详情.html"""
    return send_from_directory(PAGE_DIR, '个股数据详情.html')


# ---------- 智能分析（stock_analyzer 个股多维度分析报告） ----------
ANALYZER_DIR = os.path.join(PAGE_DIR, 'stock_analyzer')
# stock_analyzer 包目录（analyze.py 为 CLI 入口，使用项目 .venv 解释器运行）
ANALYZER_PKG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'stock_analyzer')

# 智能分析输入：股票代码格式（600577 / sh600577 / 600577.SH，大小写均可）
_ANALYZER_CODE_RE = re.compile(r'^(sh|sz|bj)?\d{6}(\.(sh|sz|bj))?$', re.I)


def _resolve_analyzer_input(raw: str):
    """智能分析输入解析：股票代码原样返回，股票名称查 stock_info_t 转换为代码。

    返回 (code, candidates)：
    - code 非 None → 唯一确定，直接使用
    - candidates 非 None → 名称匹配到多只，code 为 None
    - 两者均 None → 未匹配到任何股票
    """
    s = raw.strip()
    if _ANALYZER_CODE_RE.match(s):
        return s, None
    conn = get_mysql_connection()
    if not conn:
        raise RuntimeError('数据库连接失败，无法按名称解析股票代码')
    try:
        cur = conn.cursor()
        cur.execute("SELECT ts_code, stock_name FROM stock_info_t WHERE stock_name = %s", (s,))
        rows = cur.fetchall()
        if not rows:
            cur.execute(
                "SELECT ts_code, stock_name FROM stock_info_t WHERE stock_name LIKE %s "
                "ORDER BY ts_code LIMIT 20", (f'%{s}%',))
            rows = cur.fetchall()
    finally:
        close_connection(conn)
    if not rows:
        return None, None
    if len(rows) == 1:
        return rows[0]['ts_code'], None
    return None, [{'ts_code': r['ts_code'], 'stock_name': r['stock_name']} for r in rows]


@app.route('/analyzer')
def analyzer_page():
    """功能：智能分析页：输入股票代码生成个股走势分析报告。

    方法：GET
    参数：无
    返回：HTML 页面 pages/智能分析.html"""
    return send_from_directory(PAGE_DIR, '智能分析.html')


@app.route('/analyzer/report/<path:fname>')
def analyzer_report(fname):
    """功能：提供 pages/stock_analyzer 目录下已生成的分析报告。

    方法：GET
    参数：路径参数 fname（报告文件名，仅取 basename）
    返回：HTML 报告文件 pages/stock_analyzer/<fname>；文件不存在时 404"""
    return send_from_directory(ANALYZER_DIR, fname)


@app.route('/api/stock_analyzer/reports')
def api_stock_analyzer_reports():
    """功能：列出 pages/stock_analyzer 目录下已保存的分析报告，按日期倒序返回。

    方法：GET
    参数：无
    返回：JSON {ok, reports}"""
    items = []
    if os.path.isdir(ANALYZER_DIR):
        for fname in os.listdir(ANALYZER_DIR):
            if not fname.endswith('.html'):
                continue
            stem = fname[:-5]  # 去掉 .html
            parts = stem.rsplit('-', 2)
            if len(parts) == 3:
                name, code, d = parts
            else:  # 无法按规则解析时退化为整段文件名
                name, code, d = stem, '', ''
            fpath = os.path.join(ANALYZER_DIR, fname)
            items.append({
                'fname': fname,
                'name': name,
                'code': code,
                'date': d,
                'mtime': os.path.getmtime(fpath),
                'url': f'/analyzer/report/{fname}',
            })
    items.sort(key=lambda x: (x['date'], x['mtime']), reverse=True)
    return jsonify({'ok': True, 'reports': items})


@app.route('/api/stock_analyzer/reports', methods=['DELETE'])
def api_stock_analyzer_reports_delete():
    """功能：批量删除已保存的分析报告。请求体 {fnames: [...]}，fname 仅允许 .html 文件， 且必须落在 ANALYZER_DIR 目录下（防止路径穿越）。

    方法：DELETE
    参数：query/body 参数 fnames、fname
    返回：JSON {ok, deleted, skipped, failed, error}"""
    data = request.get_json(force=True, silent=True) or {}
    fnames = data.get('fnames') or data.get('fname') or []
    if isinstance(fnames, str):
        fnames = [fnames]
    if not fnames:
        return jsonify({'ok': False, 'error': '未指定要删除的报告'}), 400

    deleted, skipped, failed = [], [], []
    for raw in fnames:
        fname = os.path.basename(str(raw))  # 去路径，防穿越
        if not fname.endswith('.html'):
            skipped.append(fname); continue
        fpath = os.path.join(ANALYZER_DIR, fname)
        if not os.path.realpath(fpath).startswith(os.path.realpath(ANALYZER_DIR)):
            skipped.append(fname); continue   # 二次校验防穿越
        if not os.path.exists(fpath):
            skipped.append(fname); continue
        try:
            os.remove(fpath)
            deleted.append(fname)
        except OSError as e:
            failed.append({'fname': fname, 'error': str(e)[:120]})

    return jsonify({
        'ok': True,
        'deleted': deleted,
        'skipped': skipped,
        'failed': failed,
    })


# ---------------- 智能分析异步任务管理 ----------------
# 报告生成耗时较长（最长约 10 分钟），放入后台线程队列执行，
# 接口立即返回 task_id，前端轮询状态；用户切换页面不会中断分析。
class AnalyzerTask:
    __slots__ = ('tid', 'code6', 'display_code', 'name', 'status',
                 'url', 'error', 'created', 'finished',
                 'run_id', 'log', 'label', 'start', 'start_ts',
                 'end', 'duration', 'proc', 'cancelled')

    def __init__(self, tid: str, code6: str, display_code: str, name: str,
                 run_id: str, log: str, label: str, start: str, start_ts: float):
        self.tid = tid
        self.code6 = code6
        self.display_code = display_code
        self.name = name
        self.status = 'pending'       # pending / running / done / error
        self.url = None
        self.error = None
        self.created = time.time()
        self.finished = None
        # 以下字段用于写入手动任务监控（task_run_log_t.source='analyzer'）
        self.run_id = run_id          # analyzer_YYYYMMDD_HHMMSS_<code6>
        self.log = log                # manual_logs/ 下的明细日志文件名
        self.label = label            # 任务名（智能分析 · 名称(代码)）
        self.start = start            # 开始时间 'YYYY-MM-DD HH:MM:SS'
        self.start_ts = start_ts
        self.end = None
        self.duration = None
        self.proc = None              # 运行中的子进程，供手动任务页取消
        self.cancelled = False


def _analyzer_python() -> str:
    """优先使用项目 .venv 解释器（依赖齐全）；不存在时回退当前解释器。"""
    return _VENV_PY if os.path.exists(_VENV_PY) else sys.executable


class AnalyzerTaskManager:
    """后台线程队列执行分析任务，状态存进程内供前端轮询。

    - 队列有上限：满了 submit 返回 None（接口回 429），避免无限排队等待；
    - 已完成任务只保留最近 _MAX_KEEP 条，超出按结束时间淘汰，避免内存只增不减；
    - 任务字段统一通过 _update() 在锁内写入，轮询线程不会读到半更新的状态；
    - 每次提交/结束把 running→success/failed 写入 task_run_log_t（source='analyzer'），
      使智能分析任务纳入「数据同步与任务监控 → 手动任务」页统一管理。
    """

    _MAX_QUEUE = max(1, int(os.environ.get('ANALYZER_QUEUE_MAX', '20')))
    _MAX_KEEP = max(10, int(os.environ.get('ANALYZER_TASKS_KEEP', '200')))

    def __init__(self, workers: int = 2):
        self._lock = threading.Lock()
        self._tasks: dict[str, AnalyzerTask] = {}
        self._q: queue.Queue[str] = queue.Queue(maxsize=self._MAX_QUEUE)
        for _ in range(workers):
            threading.Thread(target=self._loop, daemon=True).start()

    def _update(self, task, **fields):
        """在锁内批量更新任务字段（状态/错误/结果路径）。"""
        with self._lock:
            for k, v in fields.items():
                setattr(task, k, v)

    def _prune_locked(self):
        """完成任务超出保留上限时按结束时间淘汰最旧的（调用方需持锁）。"""
        overflow = len(self._tasks) - self._MAX_KEEP
        if overflow <= 0:
            return
        done = sorted((t.finished or t.created, tid)
                      for tid, t in self._tasks.items()
                      if t.status in ('done', 'error'))
        for _, tid in done[:overflow]:
            self._tasks.pop(tid, None)

    def _loop(self):
        while True:
            tid = self._q.get()
            task = self.get(tid)
            if not task:
                continue
            if task.cancelled:      # 排队期间已被手动任务页取消
                self._update(task, status='error', error='任务已被手动取消')
                self._finalize(task)
                continue
            self._update(task, status='running')
            try:
                self._exec(task)
            except Exception as e:      # noqa: BLE001 后台任务兜底
                self._update(task, status='error', error=str(e)[:200])
            finally:
                with self._lock:
                    task.finished = time.time()
                    if task.status == 'running':
                        task.status = 'error'
                        task.error = task.error or '未知错误'
                self._finalize(task)

    def _finalize(self, task: AnalyzerTask):
        """任务结束：回写 task_run_log_t 最终状态（手动任务页据此展示成功/失败）。"""
        end_ts = task.finished or time.time()
        end_str = datetime.fromtimestamp(end_ts).strftime('%Y-%m-%d %H:%M:%S')
        duration = round(end_ts - task.start_ts, 1) if task.start_ts else None
        self._update(task, end=end_str, duration=duration)
        try:
            write_manual_run_log('analyze.py',
                                 'success' if task.status == 'done' else 'failed',
                                 task.start, end_str, duration,
                                 log=task.log, task_name=task.label,
                                 source='analyzer', run_id=task.run_id)
        except Exception:
            pass

    def _exec(self, task: AnalyzerTask):
        """调用 analyze.py 生成报告并重命名落盘，输出写入 manual_logs/ 明细日志。"""
        if task.cancelled:
            self._update(task, status='error', error='任务已被手动取消')
            return
        cmd = [_analyzer_python(), os.path.join(ANALYZER_PKG_DIR, 'analyze.py'),
               task.code6, '--out', ANALYZER_DIR, '--no-md', '--quiet']
        env = dict(os.environ)
        # 仅类 Unix 需要把 Homebrew 等路径前置；Windows 上这些 PATH 项无效且无意义
        if os.name != 'nt':
            env['PATH'] = '/usr/local/bin:/usr/bin:/bin:' + env.get('PATH', '')
        os.makedirs(MANUAL_LOG_DIR, exist_ok=True)
        log_path = os.path.join(MANUAL_LOG_DIR, task.log)
        out = ''
        with open(log_path, 'a', encoding='utf-8') as log_fp:
            try:
                proc = subprocess.Popen(cmd, cwd=ANALYZER_PKG_DIR, env=env,
                                        stdout=subprocess.PIPE,
                                        stderr=subprocess.STDOUT,
                                        text=True, encoding='utf-8',
                                        errors='replace')
            except OSError as e:
                self._update(task, status='error', error=f'启动失败：{e}')
                return
            self._update(task, proc=proc)
            try:
                out, _ = proc.communicate(timeout=600)
            except subprocess.TimeoutExpired:
                proc.kill()
                out, _ = proc.communicate()
                log_fp.write(out or '')
                self._update(task, status='error', error='分析超时（超过10分钟），请稍后重试')
                return
            log_fp.write(out or '')

        if task.cancelled:
            self._update(task, status='error', error='任务已被手动取消')
            return
        if proc.returncode != 0:
            err_lines = [ln for ln in (out or '').splitlines()
                         if ln.strip() and not ln.lstrip().startswith('[*]')]
            self._update(task, status='error', error=(
                (err_lines[-1].strip() if err_lines else '')
                or f'分析失败（退出码 {proc.returncode}）'))
            return
        # v3 输出文件名为 {code}_{name}_{YYYYMMDD}_{HHMM}.html，重命名为
        # {名称}-{代码}-{日期}.html，与已保存报告下拉框解析保持一致
        candidates_html = glob.glob(os.path.join(ANALYZER_DIR, f'{task.code6}_*.html'))
        if not candidates_html:
            self._update(task, status='error', error='分析完成但未找到生成的报告文件')
            return
        src = max(candidates_html, key=os.path.getmtime)
        parts = os.path.basename(src)[:-5].split('_')  # code, name, yyyymmdd, hhmm
        name = parts[1] if len(parts) >= 4 else task.code6
        d8 = parts[2] if len(parts) >= 4 else datetime.now().strftime('%Y%m%d')
        safe_name = re.sub(r'[\\/:*?"<>|]', '', name)
        fname = f'{safe_name}-{task.display_code}-{d8}.html'
        os.replace(src, os.path.join(ANALYZER_DIR, fname))
        self._update(task, status='done', name=safe_name,
                     url=f'/analyzer/report/{fname}')

    def submit(self, code6: str, display_code: str, name: str):
        """提交分析任务；排队已满时返回 None（由接口转成 429）。

        同时写入 task_run_log_t（source='analyzer'），使任务出现在
        「数据同步与任务监控 → 手动任务」页，并与选股策略手动任务统一管理。
        """
        now = datetime.now()
        ts = now.strftime('%Y%m%d_%H%M%S')
        tid = f'a{int(time.time() * 1000)}{random.randrange(1000)}'
        start = now.strftime('%Y-%m-%d %H:%M:%S')
        task = AnalyzerTask(tid, code6, display_code, name,
                            run_id=f'analyzer_{ts}_{code6}',
                            log=f'manual_analyzer_{code6}_{ts}.log',
                            label=f'智能分析 · {name}({display_code})',
                            start=start, start_ts=now.timestamp())
        with self._lock:
            self._tasks[tid] = task
            self._prune_locked()
        try:
            self._q.put_nowait(tid)
        except queue.Full:
            with self._lock:
                self._tasks.pop(tid, None)
            return None
        try:
            write_manual_run_log('analyze.py', 'running', start, None, None,
                                 log=task.log, task_name=task.label,
                                 source='analyzer', run_id=task.run_id)
        except Exception:
            pass
        return tid

    def cancel(self, run_id: str):
        """按 run_id 取消智能分析任务：排队中直接标记取消，运行中终止子进程。

        返回提示语；任务不存在或已结束返回 None。
        """
        with self._lock:
            task = next((t for t in self._tasks.values()
                         if t.run_id == run_id), None)
            if task is None or task.status not in ('pending', 'running'):
                return None
            task.cancelled = True
            proc = task.proc
            display = task.display_code
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
            except Exception:
                pass
            return f'已终止智能分析任务 {display}（PID={proc.pid}）'
        return f'已取消排队中的智能分析任务 {display}'

    def get(self, tid: str):   # 返回 AnalyzerTask（.venv 为 Python 3.9，避免 PEP604 注解）
        with self._lock:
            return self._tasks.get(tid)


_TASKS = AnalyzerTaskManager(workers=2)


@app.route('/api/stock_analyzer', methods=['POST'])
def api_stock_analyzer():
    """功能：调用 stock_analyzer 生成个股多维度分析报告，HTML 落盘到 pages/stock_analyzer。

    方法：POST
    参数：query/body 参数 code
    返回：JSON {ok, task_id, code, name, error, candidates}"""
    data = request.get_json(silent=True) or {}
    raw = (data.get('code') or '').strip()
    if not raw:
        return jsonify({'ok': False, 'error': '请输入股票代码或名称'}), 400

    # 输入解析：代码直接使用，名称查库转换；多只匹配时返回候选列表
    try:
        code, candidates = _resolve_analyzer_input(raw)
    except RuntimeError as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    if candidates:
        return jsonify({
            'ok': False,
            'error': f'匹配到 {len(candidates)} 只股票，请点击选择：',
            'candidates': candidates,
        }), 400
    if not code:
        return jsonify({'ok': False, 'error': f'未找到名称包含「{raw}」的股票，请检查输入'}), 400

    # 归一化为 6 位代码（剥离 sh/sz/bj 前缀或 .SH/.SZ/.BJ 后缀），并推导展示用带前缀代码
    code6 = re.sub(r'^(sh|sz|bj)', '', code.lower())
    code6 = re.sub(r'\.(sh|sz|bj)$', '', code6)
    if not re.fullmatch(r'\d{6}', code6):
        return jsonify({'ok': False, 'error': f'无法识别的股票代码：{raw}'}), 400
    if code6[0] == '6':
        display_code = 'sh' + code6
    elif code6[0] in '43' or code6[:2] in ('83', '87', '92', '88'):
        display_code = ('sz' if code6[0] == '3' else 'bj') + code6
    else:
        display_code = 'sz' + code6

    # 提交后台任务立即返回 task_id，前端轮询 /api/stock_analyzer/status
    # 获取结果；任务在后台线程队列执行，切换页面不会中断分析。
    tid = _TASKS.submit(code6, display_code, raw)
    if not tid:
        return jsonify({'ok': False,
                        'error': '分析任务排队已满（上限 %d 个），请稍后再试'
                                 % AnalyzerTaskManager._MAX_QUEUE}), 429
    return jsonify({'ok': True, 'task_id': tid, 'code': display_code, 'name': raw})


@app.route('/api/stock_analyzer/status', methods=['GET'])
def api_stock_analyzer_status():
    """功能：查询智能分析后台任务状态：pending / running / done / error。

    方法：GET
    参数：query/body 参数 task_id
    返回：JSON {ok, task_id, status, code, name, url, error}"""
    tid = (request.args.get('task_id') or '').strip()
    if not tid:
        return jsonify({'ok': False, 'error': '缺少 task_id'}), 400
    t = _TASKS.get(tid)
    if not t:
        return jsonify({'ok': False, 'error': '任务不存在或已过期'}), 404
    return jsonify({
        'ok': True,
        'task_id': t.tid,
        'status': t.status,
        'code': t.display_code,
        'name': t.name,
        'url': t.url,
        'error': t.error,
    })


@app.route('/api/stock_analyzer/image_ocr', methods=['POST'])
def api_stock_analyzer_image_ocr():
    """功能：上传股票截图，调用 module_stock_graph_orc.py 识别图中股票名称/代码。

    方法：POST
    参数：multipart 表单文件字段 image（股票截图）
    返回：JSON {ok, stocks, codes} / {ok, error}

    返回 {ok, stocks:[{ts_code, stock_name, raw, source, score}], codes:[...]}"""
    f = request.files.get('image')
    if not f or not f.filename:
        return jsonify({'ok': False, 'error': '请选择要识别的股票图片'}), 400
    ext = os.path.splitext(f.filename)[1].lower()
    if ext not in {'.png', '.jpg', '.jpeg', '.webp', '.bmp'}:
        ext = '.png'
    tmp = os.path.join(tempfile.gettempdir(),
                       f'analyzer_ocr_{os.getpid()}_{int(time.time() * 1000)}{ext}')
    f.save(tmp)
    proc = None
    try:
        # rapidocr 安装在项目 .venv（Python 3.9），与 analyze.py 一样以子进程方式调用
        py = _VENV_PY
        if not os.path.exists(py):
            py = sys.executable
        cmd = [py, os.path.join(BASE_DIR, 'module_stock_graph_orc.py'),
               tmp, '--json', '--top', '20']
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=120, cwd=BASE_DIR, encoding='utf-8')
    except subprocess.TimeoutExpired:
        return jsonify({'ok': False, 'error': '图片识别超时，请检查图片内容'}), 500
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass

    if proc.returncode != 0:
        err_lines = [ln for ln in (proc.stderr or '').splitlines() if ln.strip()]
        msg = (err_lines[-1].strip() if err_lines else '') or '图片识别失败'
        return jsonify({'ok': False, 'error': msg}), 500
    try:
        data = json.loads(proc.stdout or '[]')
    except json.JSONDecodeError:
        return jsonify({'ok': False, 'error': '图片识别失败，无法解析识别结果'}), 500
    if not data:
        return jsonify({'ok': False, 'error': '图片识别失败，请检查图片内容'}), 500
    r = data[0]
    stocks = r.get('stocks') or []
    codes = r.get('codes') or []
    if not stocks and not codes:
        return jsonify({'ok': False, 'error': '图片中未识别到股票名称或代码'}), 400
    return jsonify({'ok': True, 'stocks': stocks, 'codes': codes})


# 社保持股代码集合缓存：十大股东表约 12 万行，按股票取最新报告期再 LIKE 扫描约 0.3 秒，
# 而该数据只在季度披露后变化，缓存 10 分钟（个股详情页的 /api/stock_list 每次都用到）
_SS_HOLD_CACHE = {'ts': 0.0, 'codes': frozenset()}
_SS_HOLD_CACHE_TTL = 600


def _social_security_codes():
    """返回最新报告期十大股东/十大流通股东中含社保基金的股票代码集合（带 10 分钟缓存）。"""
    now = time.time()
    if now - _SS_HOLD_CACHE['ts'] < _SS_HOLD_CACHE_TTL:
        return _SS_HOLD_CACHE['codes']
    try:
        rows = query_db("""
            SELECT DISTINCT h.ts_code FROM stock_top10_sharehold_t h
            JOIN (SELECT ts_code, MAX(end_date) AS md FROM stock_top10_sharehold_t GROUP BY ts_code) m
              ON m.ts_code = h.ts_code AND m.md = h.end_date
            WHERE h.holder_type LIKE '%%社保%%' OR h.holder_name LIKE '%%社保%%'
        """) or []
        codes = frozenset(r['ts_code'] for r in rows if r.get('ts_code'))
    except Exception:
        return _SS_HOLD_CACHE['codes']      # 查询失败沿用旧缓存（首次为空集）
    _SS_HOLD_CACHE.update({'ts': now, 'codes': codes})
    return codes


@app.route('/api/stock_list')
def api_stock_list():
    """功能：返回某交易日全市场股票列表 JSON（成交额/总市值/流通市值已换算为亿元，保留1位小数）。 前端按总市值/股息率/换手率/成交额区间过滤、按字段排序、分页展示（每页30条）。

    方法：GET
    参数：query/body 参数 date
    返回：JSON {trade_date, count, items, error}"""
    date = request.args.get('date', '').strip()
    if not date:
        # 未传 date 时自动取全市场最新交易日
        from module_query_stock_detail import get_global_latest_trade_date
        date = get_global_latest_trade_date()
        if not date:
            return jsonify({'error': '暂无行情数据'}), 404
    from module_query_stock_detail import get_stock_list
    rows = get_stock_list(date)
    if rows is None:
        return jsonify({'error': '数据库连接失败'}), 500
    def _yi(v, divisor):  # 千元/万元 → 亿元（保留1位）
        return round(v / divisor, 1) if v is not None else None
    # 最新报告期十大股东/十大流通股东中是否有社保基金持股（供前端筛选，结果缓存 10 分钟）
    ss_set = _social_security_codes()
    items = [{
        'ts_code':              r['ts_code'],
        'stock_name':           r['stock_name'],
        'trade_date':           r['trade_date'],
        'short_strength_score': r['short_strength_score'],
        'open':                 r['open'],
        'close':                r['close'],
        'pct_chg':              r['pct_chg'],
        'amount_yi':            _yi(r['amount'], 100000),
        'turnover_rate_f':      r['turnover_rate_f'],
        'pe':                   r['pe'],
        'pe_ttm':               r['pe_ttm'],
        'pb':                   r['pb'],
        'total_mv_yi':          _yi(r['total_mv'], 10000),
        'circ_mv_yi':           _yi(r['circ_mv'], 10000),
        'dv_ttm':               r['dv_ttm'],
        'industries':           r.get('industries', ''),
        'has_social_security':  r['ts_code'] in ss_set,
    } for r in rows]
    return jsonify({'trade_date': date, 'count': len(items), 'items': items})



@app.route('/cron')
def cron_monitor():
    """功能：任务与数据监控页：展示当天定时任务（run_daily_stock_tasks.py）执行情况。

    方法：GET
    参数：无
    返回：HTML 页面 pages/任务与数据监控.html"""
    return send_from_directory(PAGE_DIR, '任务与数据监控.html')


@app.route('/data-monitor')
def data_monitor():
    """功能：数据完整性监控页：展示 stock_daily_t 表数据更新情况。

    方法：GET
    参数：无
    返回：HTML 页面 pages/数据完整性监控.html"""
    return send_from_directory(PAGE_DIR, '数据完整性监控.html')


@app.route('/manual-tasks')
def manual_tasks():
    """功能：手动任务页：展示策略选股与智能分析提交的脚本执行记录。

    方法：GET
    参数：无
    返回：HTML 页面 pages/手动任务.html"""
    return send_from_directory(PAGE_DIR, '手动任务.html')


@app.route('/backfill')
def backfill_page():
    """功能：历史数据初始化页：可视化调用 backfill_history_data.py 回补历史数据。

    方法：GET
    参数：无
    返回：HTML 页面 pages/历史数据初始化.html"""
    return send_from_directory(PAGE_DIR, '历史数据初始化.html')


@app.route('/api/manual_tasks')
def api_manual_tasks():
    """功能：手动任务数据：选股策略 + 智能分析的手动执行记录
    （task_run_log_t.source='strategy' / 'analyzer'）。

    方法：GET
    参数：query/body 参数 limit
    返回：JSON {summary, tasks, error}

    查询参数：
          limit=200   最多返回记录数（按开始时间倒序）
        响应：{summary: 今日KPI, tasks: [...]}；运行中的任务合并进程内存实时状态。"""
    try:
        limit = max(1, min(int(request.args.get('limit', 200)), 1000))
    except (TypeError, ValueError):
        limit = 200

    tasks = query_manual_tasks(limit)
    if tasks is None:
        return jsonify({'error': '数据库连接失败'}), 500

    # 合并进程内实时状态（Flask 重启后 DB 中 running 记录无法自动收口，以内存为准）
    with _manual_lock:
        live = {name: {k: v for k, v in st.items() if k != 'proc'}
                for name, st in _manual_state.items()}
    for t in tasks:
        st = live.get(t['script'])
        if st and (t['status'] == 'running' or st.get('status') == 'running'):
            t['status'] = st.get('status', t['status'])
            t['start'] = st.get('start') or t['start']
            t['end'] = st.get('end')
            t['duration'] = st.get('duration')
            t['log'] = st.get('log') or t['log']

    summary = query_manual_today_summary()
    if summary is None:
        summary = {'total': 0, 'success': 0, 'failed': 0, 'running': 0}
    return jsonify({'summary': summary, 'tasks': tasks})


@app.route('/api/manual_task_cancel', methods=['POST'])
def api_manual_task_cancel():
    """功能：取消手动任务（终止运行中的子进程）。

    方法：POST
    参数：query/body 参数 run_id、script
    返回：JSON {ok, pid, killed, message, error}

    请求体：{run_id? : 运行编号, script? : 脚本名}
        至少传一个。返回：{ok, pid, message}
        智能分析任务（run_id 以 analyzer_ 开头 / script=analyze.py）转交
        AnalyzerTaskManager 处理。"""
    payload = request.get_json(silent=True) or {}
    run_id = (payload.get('run_id') or '').strip()
    script = (payload.get('script') or '').strip()
    if not run_id and not script:
        return jsonify({'ok': False, 'error': '需传 run_id 或 script'}), 400

    # 智能分析任务（source='analyzer'）由进程内 AnalyzerTaskManager 管理
    if run_id.startswith('analyzer_') or script == 'analyze.py':
        message = _TASKS.cancel(run_id)
        if not message:
            return jsonify({'ok': False, 'error': '任务不在运行中或已结束'}), 404
        return jsonify({'ok': True, 'killed': True, 'message': message})

    target_pid = None
    killed = False
    with _manual_lock:
        if script:
            st = _manual_state.get(script)
        else:
            # 按 run_id 反查脚本名
            st = None
            for nm, s in _manual_state.items():
                if s.get('run_id') == run_id:
                    st = s; script = nm; break
        if not st or st.get('status') != 'running':
            return jsonify({'ok': False, 'error': '任务不在运行中或已结束'}), 404
        target_pid = st.get('pid')
        proc = st.get('proc')
        try:
            if proc and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=3)
                killed = True
        except Exception:
            pass
        # 状态标记为 cancelled，后台 reap 线程若未结束会检测到 rc != 0 写 failed，
        # 但我们已显式 kill，rc 会返回非 0；这里 reap 线程会写 failed。
        # 为了让用户感知到「已取消」，显式更新状态标签（DB 记录保留 reap 线程写入）。
        if killed:
            st['status'] = 'cancelled'
            st['end'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            st['rc'] = -15
            st['duration'] = round((datetime.now() - datetime.strptime(st['start'], '%Y-%m-%d %H:%M:%S')).total_seconds(), 1) if st.get('start') else None
    return jsonify({'ok': True, 'pid': target_pid, 'killed': killed,
                    'message': ('已终止进程 PID=%s' % target_pid) if killed else '进程已不存在'})


# 数据完整性监控结果缓存：该页统计需逐表 COUNT(*)，当日数据批次跑完后基本不变，
# 5 分钟内复用同一结果，避免每次刷新都扫全库大表。
_DATA_MONITOR_CACHE = {}
_DATA_MONITOR_TTL = 300


@app.route('/api/stock_data_monitor')
def api_stock_data_monitor():
    """功能：数据完整性监控 API：实时查询数据库返回监控数据 JSON。

    方法：GET
    参数：query 参数 start_date、end_date（可选，YYYYMMDD；只传 start_date 时截止最新交易日）
    返回：JSON（监控结果，结构由 monitor_data_update_complete.collect_data 生成）

    可选参数：
          start_date（YYYYMMDD）：起始交易日，截止最新交易日
          end_date（YYYYMMDD）：结束交易日（需与 start_date 同时传）
        不传日期时默认最近 10 个交易日。
    备注：结果按（start_date, end_date）缓存 5 分钟。"""
    try:
        from monitor_data_update_complete import collect_data, _json_default
        start_date = (request.args.get('start_date') or '').strip()
        end_date = (request.args.get('end_date') or '').strip()
        now = time.time()
        key = (start_date, end_date)
        hit = _DATA_MONITOR_CACHE.get(key)
        if hit and now - hit[0] < _DATA_MONITOR_TTL:
            body = hit[1]
        else:
            if start_date and end_date:
                data = collect_data(start_date=start_date, end_date=end_date)
            elif start_date:
                data = collect_data(start_date=start_date)
            else:
                data = collect_data(days=10)
            # batch_duration_sec 等 DECIMAL 字段经 _json_default 转为 float
            body = json.dumps(data, ensure_ascii=False, default=_json_default)
            _DATA_MONITOR_CACHE[key] = (now, body)
        return app.response_class(body, mimetype='application/json')
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route('/mri')
def mri_dashboard():
    """功能：A股大盘风险指数（MRI 实时仪表盘），由 report_market_risk_metrix.py 生成。

    方法：GET
    参数：无
    返回：HTML 页面 pages/A股大盘风险指数MRI.html

    备注：当前无导航入口，仅支持直接访问 URL；页面文件由 report_market_risk_metrix.py 生成。"""
    path = os.path.join(PAGE_DIR, 'A股大盘风险指数MRI.html')
    if not os.path.exists(path):
        return ('<!DOCTYPE html><meta charset="utf-8">'
                '<title>MRI 仪表盘未生成</title><body style="font-family:sans-serif;padding:40px">'
                '<h2>MRI 实时仪表盘尚未生成</h2>'
                '<p>请先运行 <code>python report_market_risk_metrix.py</code> 生成报告。</p>'
                '<p><a href="/">返回首页</a></p></body>'), 404
    return send_from_directory(PAGE_DIR, 'A股大盘风险指数MRI.html')


@app.route('/sss/framework')
def sss_framework_page():
    """功能：股票短期强弱指标体系说明页面。

    方法：GET
    参数：无
    返回：HTML 页面 pages/股票短期强弱指标体系说明.html"""
    return send_from_directory(PAGE_DIR, '股票短期强弱指标体系说明.html')


@app.route('/mri/framework')
def mri_framework():
    """功能：A股大盘风险指标体系说明页。

    方法：GET
    参数：无
    返回：HTML 页面 pages/A股大盘风险指标体系说明.html"""
    return send_from_directory(PAGE_DIR, 'A股大盘风险指标体系说明.html')


@app.route('/market-overview')
def market_overview():
    """功能：大盘指标概览页（15 指标仪表盘），由 report_market_overview_metrix.py 生成。

    方法：GET
    参数：无
    返回：HTML 页面 pages/大盘指标概览.html"""
    path = os.path.join(PAGE_DIR, '大盘指标概览.html')
    if not os.path.exists(path):
        return ('<!DOCTYPE html><meta charset="utf-8">'
                '<title>大盘指标概览未生成</title><body style="font-family:sans-serif;padding:40px">'
                '<h2>大盘指标概览页面尚未生成</h2>'
                '<p>请先运行 <code>python report_market_overview_metrix.py</code> 生成数据。</p>'
                '<p><a href="/">返回首页</a></p></body>'), 404
    return send_from_directory(PAGE_DIR, '大盘指标概览.html')


# 头部核心指数概览 / 核心宽基ETF成交额口径（与 report_market_overview_metrix.py 保持一致）
_OVERVIEW_INDEX_NAMES = [('000001.SH', '上证指数'), ('000688.SH', '科创50'),
                         ('399006.SZ', '创业板指'), ('000985.CSI', '中证全指')]
# 核心宽基ETF类别：(类别主指数, 类别名, 纳入统计的全部跟踪指数)
# 同一指数系列合并统计：中证500含中证A500，科创50含科创100，创业板含创业板50
_OVERVIEW_ETF_CATEGORIES = [
    ('000016.SH', '上证50ETF', ['000016.SH']),
    ('000300.SH', '沪深300ETF', ['000300.SH']),
    ('000905.SH', '中证500ETF', ['000905.SH', '000510.SH']),
    ('000852.SH', '中证1000ETF', ['000852.SH']),
    ('932000.CSI', '中证2000ETF', ['932000.CSI']),
    ('000688.SH', '科创50ETF', ['000688.SH', '000698.SH']),
    ('399006.SZ', '创业板ETF', ['399006.SZ', '399673.SZ']),
]


def _fetch_market_overview_snapshot(conn, date):
    """按交易日从快照表构建大盘指标响应（最新/历史共用同一数据通路）。

    返回响应 dict；该交易日无指标记录时返回 None。
    """
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT metric_key, metric_group, metric_name, metric_value, metric_unit, "
            "metric_source, metric_status, metric_note, update_time "
            "FROM market_overview_metric_daily_t WHERE trade_date = %s "
            "ORDER BY metric_key", (date,))
        rows = cur.fetchall()
        if not rows:
            return None

        # 头部核心指数概览（index_daily_t 取当日数据）
        indices = []
        etf_amounts = {'trade_date': None, 'items': []}
        try:
            codes = [c for c, _ in _OVERVIEW_INDEX_NAMES]
            ph = ','.join(['%s'] * len(codes))
            cur.execute(
                "SELECT ts_code, trade_date, close, `change`, pct_chg, amount "
                f"FROM index_daily_t WHERE trade_date = %s AND ts_code IN ({ph})",
                [date, *codes])
            idx_rows = {r['ts_code']: r for r in cur.fetchall()}
            for c, n in _OVERVIEW_INDEX_NAMES:
                r = idx_rows.get(c)
                if not r:
                    continue
                amt = r['amount']
                indices.append({
                    'ts_code': c, 'name': n, 'trade_date': str(r['trade_date']),
                    'close': float(r['close']) if r['close'] is not None else None,
                    'change': float(r['change']) if r['change'] is not None else None,
                    'pct_chg': float(r['pct_chg']) if r['pct_chg'] is not None else None,
                    # amount 单位千元 → 亿元
                    'amount_yi': round(float(amt) / 100000, 1) if amt else None,
                })

            # 核心宽基ETF当日成交额（同一指数系列合并，按类别加总全部ETF；单位千元→亿元）
            cur.execute(
                "SELECT MAX(trade_date) AS d FROM etf_daily_t WHERE trade_date <= %s", (date,))
            e = cur.fetchone()
            etf_date = str(e['d']) if e and e['d'] else None
            if etf_date:
                ecodes = sorted({x for _, _, cs in _OVERVIEW_ETF_CATEGORIES for x in cs})
                eph = ','.join(['%s'] * len(ecodes))
                cur.execute(
                    "SELECT b.index_code, COUNT(*) AS etf_cnt, SUM(d.amount) AS amount_qian "
                    "FROM etf_daily_t d JOIN etf_basic_t b "
                    "  ON d.ts_code = b.ts_code COLLATE utf8mb4_unicode_ci "
                    f"WHERE d.trade_date = %s AND b.index_code IN ({eph}) "
                    "GROUP BY b.index_code",
                    [etf_date, *ecodes])
                erows = {r['index_code']: r for r in cur.fetchall()}
                items = []
                for c, n, codes in _OVERVIEW_ETF_CATEGORIES:
                    hit = [erows[x] for x in codes if x in erows]
                    amt = sum(float(r['amount_qian']) for r in hit if r['amount_qian'])
                    items.append({
                        'index_code': c, 'name': n, 'index_codes': codes,
                        'etf_count': sum(int(r['etf_cnt']) for r in hit),
                        'amount_yi': round(amt / 100000, 2) if amt else None,
                    })
                etf_amounts = {'trade_date': etf_date, 'items': items}
        except Exception:
            indices = []
            etf_amounts = {'trade_date': None, 'items': []}

        metrics = [{
            'key': r['metric_key'], 'group': r['metric_group'], 'name': r['metric_name'],
            'value': float(r['metric_value']) if r['metric_value'] is not None else None,
            'unit': r['metric_unit'], 'source': r['metric_source'] or '',
            'status': r['metric_status'] or 'ok', 'note': r['metric_note'] or '',
        } for r in rows]
        ok_count = sum(1 for m in metrics if m['status'] == 'ok')
        updated = rows[0]['update_time']
        return {
            'trade_date': date,
            'generated_at': updated.strftime('%Y-%m-%d %H:%M:%S') if updated else '',
            'ok_count': ok_count, 'total_count': len(metrics), 'metrics': metrics,
            'indices': indices, 'etf_amounts': etf_amounts,
        }
    finally:
        cur.close()


@app.route('/api/market_overview_metrics')
def api_market_overview_metrics():
    """功能：返回大盘指标体系数据 JSON。

    方法：GET
    参数：query/body 参数 date
    返回：JSON {error}；JSON（结构见实现说明）

    最新与历史交易日统一走 market_overview_metric_daily_t 快照表：
          - 无 date：自动取快照表最新交易日；
          - date=YYYYMMDD：查询指定交易日；
          - 快照表暂无数据时，最新口径回退读取 market_overview_metrics.json。"""
    date = (request.args.get('date') or '').strip()
    if date and not re.fullmatch(r'\d{8}', date):
        return jsonify({'error': '日期格式应为 YYYYMMDD'}), 400

    conn = get_mysql_connection()
    if conn:
        try:
            if not date:
                cur = conn.cursor()
                try:
                    cur.execute("SELECT MAX(trade_date) AS d FROM market_overview_metric_daily_t")
                    row = cur.fetchone()
                finally:
                    cur.close()
                date = str(row['d']) if row and row.get('d') else ''
            if date:
                payload = _fetch_market_overview_snapshot(conn, date)
                if payload is not None:
                    return jsonify(payload)
                if request.args.get('date'):
                    return jsonify({'error': f'{date} 暂无指标数据（该日可能未运行计算或非交易日）'}), 404
        finally:
            close_connection(conn)
    elif request.args.get('date'):
        return jsonify({'error': '数据库连接失败'}), 500

    # 最新口径且快照表暂无数据：兼容读取计算脚本生成的 JSON
    path = os.path.join(PAGE_DIR, 'market_overview_metrics.json')
    if not os.path.exists(path):
        return jsonify({'error': '数据尚未生成，请先点击「刷新数据」'}), 404
    with open(path, encoding='utf-8') as f:
        return jsonify(json.load(f))


# 大盘指标概览头部外部指标：tushare 实时拉取（带 10 分钟缓存，避免频繁请求）
_TS_TOKEN = '228556619d635e28811329f4ecf6c70ae9ab57cc7a4e4d9b3b540ff3'
_RATE_FX_CACHE = {'ts': 0.0, 'data': None}


@app.route('/api/market_overview_rate_fx')
def api_market_overview_rate_fx():
    """功能：返回大盘指标概览头部新增的两个指标：美国10年期国债收益率、人民币兑美元汇率。

    方法：GET
    参数：无
    返回：JSON {ok, us10y:{value, prev, date}, usdcny:{value, prev, date}} 或 {error}

    数据来源：tushare
        - us_tycr  美国国债收益率曲线利率（doc_id=222），取 y10 列
        - fx_daily 外汇日线行情（doc_id=517），取 USDCNH.FXCM 的买卖中间价
    结果缓存 10 分钟。"""
    now = time.time()
    if _RATE_FX_CACHE['data'] and now - _RATE_FX_CACHE['ts'] < 600:
        return jsonify(_RATE_FX_CACHE['data'])

    try:
        import tushare as ts
        pro = ts.pro_api(_TS_TOKEN)
    except Exception as e:
        return jsonify({'error': f'tushare 不可用：{e}'}), 500

    end = datetime.now().strftime('%Y%m%d')
    start = (datetime.now() - timedelta(days=15)).strftime('%Y%m%d')
    out = {'ok': True}
    warnings = []

    try:
        ty = pro.us_tycr(start_date=start, end_date=end)
        if ty is not None and len(ty):
            ty = ty.sort_values('date', ascending=False).dropna(subset=['y10'])
        if ty is not None and len(ty):
            out['us10y'] = {
                'value': round(float(ty.iloc[0]['y10']), 2),
                'prev': round(float(ty.iloc[1]['y10']), 2) if len(ty) > 1 else None,
                'date': str(ty.iloc[0]['date']),
            }
    except Exception as e:
        warnings.append(f'美国国债收益率获取失败：{e}')

    try:
        fx = pro.fx_daily(ts_code='USDCNH.FXCM', start_date=start, end_date=end)
        if fx is not None and len(fx):
            fx = fx.sort_values('trade_date', ascending=False).dropna(subset=['bid_close', 'ask_close'])
            mid = (fx['bid_close'].astype(float) + fx['ask_close'].astype(float)) / 2
            out['usdcny'] = {
                'value': round(float(mid.iloc[0]), 4),
                'prev': round(float(mid.iloc[1]), 4) if len(mid) > 1 else None,
                'date': str(fx.iloc[0]['trade_date']),
            }
    except Exception as e:
        warnings.append(f'汇率获取失败：{e}')

    if 'us10y' not in out and 'usdcny' not in out:
        return jsonify({'error': '；'.join(warnings) or 'tushare 返回空数据'}), 502
    if warnings:
        out['warnings'] = warnings

    _RATE_FX_CACHE['ts'] = now
    _RATE_FX_CACHE['data'] = out
    return jsonify(out)


@app.route('/api/market_overview_charts')
def api_market_overview_charts():
    """功能：返回大盘指标概览页走势图数据：basis（期现差 IF/IC/IM）+ rzrq（融资融券时序）。

    方法：GET
    参数：无
    返回：JSON {basis, rzrq, error}

    数据来源：report_market_overview_metrix.py 写入的 market_overview_metrics.json，
        不再依赖旧的 market_overall_data.json / report_market_overall_html.py。"""
    path = os.path.join(PAGE_DIR, 'market_overview_metrics.json')
    if not os.path.exists(path):
        return jsonify({'error': '数据尚未生成，请先运行 report_market_overview_metrix.py'}), 404
    with open(path, encoding='utf-8') as f:
        data = json.load(f)
    return jsonify({
        'basis': data.get('basis', {}),
        'rzrq': data.get('rzrq', {}),
    })


# 头部指数概览支持K线查询的指数白名单（与 report_market_overview_metrix.INDEX_OVERVIEW_CODES 一致）
_INDEX_KLINE_WHITELIST = {'000001.SH', '000688.SH', '399006.SZ', '000985.CSI'}


@app.route('/api/market_overview_index_kline')
def api_market_overview_index_kline():
    """功能：返回指定指数近 N 个交易日（默认400，最多500）的日K线数据（index_daily_t，升序）。

    方法：GET
    参数：query/body 参数 code、days
    返回：JSON {ts_code, stock_name, klines, vols, amounts, marks, basic, error}"""
    code = (request.args.get('code') or '').strip()
    days = (request.args.get('days') or '400').strip()
    if code not in _INDEX_KLINE_WHITELIST:
        return jsonify({'error': '不支持的指数代码'}), 400
    try:
        days = max(1, min(int(days), 500))
    except ValueError:
        days = 400
    conn = get_mysql_connection()
    if not conn:
        return jsonify({'error': '数据库连接失败'}), 500
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT trade_date, open, high, low, close, pct_chg, vol, amount "
            "FROM index_daily_t WHERE ts_code = %s "
            "ORDER BY trade_date DESC LIMIT %s", (code, days))
        rows = cur.fetchall()
        cur.close()
    finally:
        close_connection(conn)
    # 升序返回，便于K线按时间正序渲染；字段结构与统一K线组件（/api/kline）保持一致
    rows = sorted(rows, key=lambda r: str(r['trade_date']))
    klines, vols, amounts = [], [], []
    for r in rows:
        klines.append({
            'date': _fmt_date(str(r['trade_date'])),
            'ohlc': [float(r['open']), float(r['close']), float(r['low']), float(r['high'])],
            'pct_chg': float(r['pct_chg']) if r['pct_chg'] is not None else None,
        })
        vols.append(float(r['vol']) if r['vol'] is not None else None)
        amounts.append(float(r['amount']) if r['amount'] is not None else None)
    return jsonify({
        'ts_code': code,
        'stock_name': None,
        'klines': klines,
        'vols': vols,
        'amounts': amounts,
        'marks': [],
        'basic': None,
    })


# 核心宽基ETF类别主指数 → 纳入统计的全部跟踪指数（与 _OVERVIEW_ETF_CATEGORIES 一致）
_ETF_TREND_CATEGORIES = {c: codes for c, _, codes in _OVERVIEW_ETF_CATEGORIES}


@app.route('/api/market_overview_etf_trend')
def api_market_overview_etf_trend():
    """功能：返回指定核心宽基ETF类别近 N 个交易日（默认30）的合计成交额走势（亿元，升序）。

    方法：GET
    参数：query/body 参数 index_code、days
    返回：JSON {ok, index_code, count, points, error}

    口径与核心宽基ETF当日成交额列表一致：同一指数系列合并后加总该类别下全部ETF。
        index_code 仅限 5 类核心宽基（上证50/沪深300/中证500/科创50/创业板）。"""
    index_code = (request.args.get('index_code') or '').strip()
    days = (request.args.get('days') or '30').strip()
    if index_code not in _ETF_TREND_CATEGORIES:
        return jsonify({'error': '不支持的ETF类别'}), 400
    try:
        days = max(1, min(int(days), 400))
    except ValueError:
        days = 30
    conn = get_mysql_connection()
    if not conn:
        return jsonify({'error': '数据库连接失败'}), 500
    try:
        cur = conn.cursor()
        # 取最近 N 个有 ETF 数据的交易日（升序）
        cur.execute(
            "SELECT trade_date FROM (SELECT DISTINCT trade_date FROM etf_daily_t "
            "ORDER BY trade_date DESC LIMIT %s) t ORDER BY trade_date", (days,))
        dates = [str(r['trade_date']) for r in cur.fetchall()]
        if not dates:
            cur.close()
            return jsonify({'error': '无ETF日线数据'}), 404
        placeholders = ','.join(['%s'] * len(dates))
        cat_codes = _ETF_TREND_CATEGORIES[index_code]
        cph = ','.join(['%s'] * len(cat_codes))
        cur.execute(
            f"SELECT d.trade_date, SUM(d.amount) AS amount_qian "
            f"FROM etf_daily_t d "
            f"JOIN etf_basic_t b ON d.ts_code = b.ts_code COLLATE utf8mb4_unicode_ci "
            f"WHERE d.trade_date IN ({placeholders}) AND b.index_code IN ({cph}) "
            f"GROUP BY d.trade_date ORDER BY d.trade_date",
            [*dates, *cat_codes])
        amounts = {str(r['trade_date']): r['amount_qian'] for r in cur.fetchall()}
        cur.close()
    finally:
        close_connection(conn)
    points = [{
        'trade_date': d,
        'amount_yi': round(float(amounts[d]) / 100000, 2) if amounts.get(d) else 0.0,
    } for d in dates]
    return jsonify({'ok': True, 'index_code': index_code, 'count': len(points), 'points': points})


# 核心宽基指数成分股涨跌统计（index_member_t × stock_daily_t）
_OVERVIEW_BREADTH_INDICES = [('000300.SH', '沪深300'), ('000905.SH', '中证500'),
                             ('000852.SH', '中证1000'), ('932000.CSI', '中证2000')]


@app.route('/api/market_overview_ashare_breadth')
def api_market_overview_ashare_breadth():
    """功能：返回指定交易日四大宽基指数成分股的涨跌幅中位数与涨跌比。

    方法：GET
    参数：query/body 参数 date
    返回：JSON {ok, trade_date, items, error}

    涨跌幅中位数：成分股当日 pct_chg 的中位数；
        涨跌比：上涨家数 / 下跌家数（无下跌时返回 null）。
        成分股名单来自 index_member_t（update_index_member.py 按月刷新）。"""
    date = (request.args.get('date') or '').strip()
    if date and not re.fullmatch(r'\d{8}', date):
        return jsonify({'error': '日期格式应为 YYYYMMDD'}), 400
    if not date:
        rows = query_db("SELECT MAX(trade_date) AS d FROM stock_daily_t")
        if rows is None:
            return jsonify({'error': '数据库连接失败'}), 500
        date = rows[0]['d'] if rows else None
    if not date:
        return jsonify({'ok': True, 'trade_date': '', 'items': []})

    items = []
    for code, name in _OVERVIEW_BREADTH_INDICES:
        rows = query_db("""
            SELECT d.pct_chg
            FROM stock_daily_t d
            JOIN index_member_t m ON m.ts_code = d.ts_code
            WHERE d.trade_date = %s AND m.index_code = %s AND d.pct_chg IS NOT NULL
        """, (date, code))
        if rows is None:
            return jsonify({'error': '数据库连接失败'}), 500
        vals = sorted(float(r['pct_chg']) for r in rows)
        n = len(vals)
        if n:
            mid = n // 2
            median = vals[mid] if n % 2 else (vals[mid - 1] + vals[mid]) / 2
            median = round(median, 2)
        else:
            median = None
        up = sum(1 for v in vals if v > 0)
        down = sum(1 for v in vals if v < 0)
        items.append({
            'index_code': code, 'name': name,
            'stock_count': n, 'up': up, 'down': down, 'flat': n - up - down,
            'median_pct': median,
            'ratio': round(up / down, 2) if down else None,
        })

    # 同步写入日表，保证历史走势包含最新交易日（写入失败不影响接口返回）
    try:
        conn = get_mysql_connection()
        if conn:
            try:
                with conn.cursor() as cur:
                    cur.executemany(
                        "INSERT INTO index_breadth_daily_t "
                        "(trade_date, index_code, index_name, stock_count, up_count, "
                        " down_count, flat_count, median_pct, ratio) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) "
                        "ON DUPLICATE KEY UPDATE index_name=VALUES(index_name), "
                        "stock_count=VALUES(stock_count), up_count=VALUES(up_count), "
                        "down_count=VALUES(down_count), flat_count=VALUES(flat_count), "
                        "median_pct=VALUES(median_pct), ratio=VALUES(ratio)",
                        [(date, it['index_code'], it['name'], it['stock_count'], it['up'],
                          it['down'], it['flat'], it['median_pct'], it['ratio'])
                         for it in items])
                conn.commit()
            finally:
                close_connection(conn)
    except Exception:
        pass
    return jsonify({'ok': True, 'trade_date': date, 'items': items})


@app.route('/api/market_overview_index_breadth_history')
def api_market_overview_index_breadth_history():
    """功能：返回指定核心宽基指数近 N 个交易日的涨跌幅中位数与涨跌比走势（升序）。

    方法：GET
    参数：query/body 参数 index_code、days
    返回：JSON {ok, index_code, name, count, points, error}"""
    index_code = (request.args.get('index_code') or '').strip()
    days = (request.args.get('days') or '300').strip()
    if index_code not in {c for c, _ in _OVERVIEW_BREADTH_INDICES}:
        return jsonify({'error': '不支持的指数代码'}), 400
    try:
        days = max(1, min(int(days), 400))
    except ValueError:
        days = 300
    rows = query_db("""
        SELECT trade_date, stock_count, up_count, down_count, median_pct, ratio
        FROM index_breadth_daily_t
        WHERE index_code = %s
        ORDER BY trade_date DESC
        LIMIT %s
    """, (index_code, days))
    if rows is None:
        return jsonify({'error': '数据库连接失败'}), 500
    points = [{
        'trade_date': str(r['trade_date']),
        'stock_count': int(r['stock_count'] or 0),
        'up': int(r['up_count'] or 0),
        'down': int(r['down_count'] or 0),
        'median_pct': float(r['median_pct']) if r['median_pct'] is not None else None,
        'ratio': float(r['ratio']) if r['ratio'] is not None else None,
    } for r in reversed(rows)]
    name = dict(_OVERVIEW_BREADTH_INDICES).get(index_code, index_code)
    return jsonify({'ok': True, 'index_code': index_code, 'name': name,
                    'count': len(points), 'points': points})


# ---------------- 股指期货多空持仓（中金所前20名会员口径，update_cffex_position.py 采集） ----------------
_CFFEX_PRODUCTS = {'IF', 'IH', 'IC', 'IM'}


@app.route('/api/cffex_position_list')
def api_cffex_position_list():
    """功能：返回最近一个交易日（或指定日）四大期指主力合约多空持仓列表。

    方法：GET
    参数：query/body 参数 date
    返回：JSON {ok, trading_day, items, error}"""
    date = (request.args.get('date') or '').strip()
    conn = get_mysql_connection()
    if not conn:
        return jsonify({'error': '数据库连接失败'}), 500
    try:
        cur = conn.cursor()
        if date:
            cur.execute(
                "SELECT trading_day, product, product_cn, instrument, long_total, long_chg, "
                "       short_total, short_chg, net_position, net_chg, long_ratio, volume_total "
                "FROM cffex_position_daily_t WHERE trading_day=%s AND is_main=1 "
                "ORDER BY FIELD(product,'IF','IH','IC','IM')", (date,))
            rows = cur.fetchall()
        else:
            cur.execute(
                "SELECT trading_day, product, product_cn, instrument, long_total, long_chg, "
                "       short_total, short_chg, net_position, net_chg, long_ratio, volume_total "
                "FROM cffex_position_daily_t "
                "WHERE is_main=1 AND trading_day=(SELECT MAX(trading_day) FROM cffex_position_daily_t) "
                "ORDER BY FIELD(product,'IF','IH','IC','IM')")
            rows = cur.fetchall()
        cur.close()
    finally:
        close_connection(conn)
    items = [{
        'trading_day': str(r['trading_day']),
        'product': r['product'],
        'product_cn': r.get('product_cn') or '',
        'instrument': r['instrument'],
        'long_total': r['long_total'],
        'long_chg': r['long_chg'],
        'short_total': r['short_total'],
        'short_chg': r['short_chg'],
        'net_position': r['net_position'],
        'net_chg': r['net_chg'],
        'long_ratio': float(r['long_ratio']) if r.get('long_ratio') is not None else None,
        'volume_total': r['volume_total'],
    } for r in rows]
    return jsonify({'ok': True,
                    'trading_day': items[0]['trading_day'] if items else '',
                    'items': items})


@app.route('/api/cffex_position_trend')
def api_cffex_position_trend():
    """功能：返回指定品种主力合约近 N 个交易日（默认30）的多空持仓走势（升序）。

    方法：GET
    参数：query/body 参数 product、days
    返回：JSON {ok, product, count, points, error}"""
    product = (request.args.get('product') or '').strip().upper()
    days = (request.args.get('days') or '30').strip()
    if product not in _CFFEX_PRODUCTS:
        return jsonify({'error': '不支持的品种'}), 400
    try:
        days = max(1, min(int(days), 400))
    except ValueError:
        days = 30
    conn = get_mysql_connection()
    if not conn:
        return jsonify({'error': '数据库连接失败'}), 500
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT trading_day, instrument, long_total, short_total, net_position, "
            "       long_chg, short_chg "
            "FROM cffex_position_daily_t WHERE product=%s AND is_main=1 "
            "ORDER BY trading_day DESC LIMIT %s", (product, days))
        rows = cur.fetchall()
        cur.close()
    finally:
        close_connection(conn)
    rows = sorted(rows, key=lambda r: str(r['trading_day']))   # 升序
    points = [{
        'trade_date': str(r['trading_day']),
        'instrument': r['instrument'],
        'long_total': r['long_total'],
        'short_total': r['short_total'],
        'net_position': r['net_position'],
        'long_chg': r['long_chg'],
        'short_chg': r['short_chg'],
    } for r in rows]
    return jsonify({'ok': True, 'product': product, 'count': len(points), 'points': points})


# 涨跌幅分布：内存缓存（按 latest_date + window 命中，避免每次页面加载重算 ~1.3s）
_RET_DIST_CACHE = {}

@app.route('/api/market_overview_ashare_return_dist')
def api_market_overview_ashare_return_dist():
    """功能：A股涨跌幅分布柱图。

    方法：GET
    参数：query/body 参数 window
    返回：JSON {error, latest_date}；JSON（结构见实现说明）

    query: window — 基准窗口。
            ytd    : 当年年初至今（以最近一个交易日为终点，基准为当年首个交易日）。
            year   : 近 250 交易日（默认，历史兼容）。
        口径：涨跌幅 = 最新前复权收盘价 / 基准日前复权收盘价 - 1
             前复权价 = 不复权close × 当日qfq_adj_factor / 最新日qfq_adj_factor
        分箱：-100% 起、步长 20%，末档 [100%, +∞)，超 -100% 并入首档。
        自动剔除基准日尚未上市、停牌或复权因子缺失的股票。"""
    window = request.args.get('window', 'year')
    if window not in ('year', 'ytd'):
        window = 'year'
    conn = get_mysql_connection()
    if not conn:
        return jsonify({'error': '数据库连接失败'}), 500
    try:
        cur = conn.cursor()
        cur.execute("SELECT MAX(trade_date) AS d FROM stock_daily_t")
        latest_date = str(cur.fetchone()['d'])

        # 缓存命中
        ck = f'{latest_date}|{window}'
        if _RET_DIST_CACHE.get('ck') == ck and _RET_DIST_CACHE.get('data') is not None:
            return jsonify(_RET_DIST_CACHE['data'])

        if window == 'ytd':
            year = latest_date[:4]
            cur.execute(
                "SELECT MIN(trade_date) AS d FROM stock_daily_t WHERE trade_date >= %s",
                (year + '0101',))
            row = cur.fetchone()
            base_date = str(row['d']) if row and row['d'] else None
        else:
            cur.execute(
                "SELECT trade_date FROM ("
                "  SELECT DISTINCT trade_date FROM stock_daily_t ORDER BY trade_date DESC LIMIT 250"
                ") x ORDER BY trade_date ASC LIMIT 1")
            base_date = str(cur.fetchone()['trade_date'])

        if not base_date:
            return jsonify({'error': '无法确定基准日'}), 400

        cur.execute(
            "SELECT l.ts_code AS code, "
            "       (l.close * l.qfq_adj_factor) / (b.close * b.qfq_adj_factor) - 1 AS ret "
            "FROM stock_daily_t l "
            "JOIN stock_daily_t b ON l.ts_code = b.ts_code "
            "WHERE l.trade_date = %s AND b.trade_date = %s "
            "  AND l.qfq_adj_factor IS NOT NULL AND b.qfq_adj_factor IS NOT NULL "
            "  AND b.close > 0 AND l.close > 0",
            (latest_date, base_date))
        rows = cur.fetchall()
    finally:
        close_connection(conn)

    rets = [float(r['ret']) * 100 for r in rows]
    total = len(rets)
    if total == 0:
        return jsonify({'error': '无可用数据', 'latest_date': latest_date}), 404

    # 分箱：-100% 起、步长 20%，末档 [100%, +∞)
    start, step = -100.0, 20.0
    edges = [start + i * step for i in range(int((100 - start) // step) + 1)]  # -100..100
    labels = [f'[{edges[i]:+.0f}%, {edges[i+1]:+.0f}%)' for i in range(len(edges) - 1)]
    labels.append(f'[{edges[-1]:+.0f}%, +∞)')
    counts = [0] * len(labels)
    n_bins = len(labels)
    for v in rets:
        if v < edges[0]:
            idx = 0
        elif v >= edges[-1]:
            idx = n_bins - 1
        else:
            idx = 0
            for i in range(len(edges) - 1):
                if v < edges[i + 1]:
                    idx = i
                    break
        counts[idx] += 1

    bins = []
    for i, lab in enumerate(labels):
        bins.append({
            'range': lab,
            'count': counts[i],
            'pct': round(counts[i] / total * 100, 2),
            'mid': round((edges[i] + (edges[i + 1] if i + 1 < len(edges) else edges[-1] + step)) / 2, 1),
        })

    import statistics
    median = round(statistics.median(rets), 2)
    positive_pct = round(sum(1 for v in rets if v > 0) / total * 100, 2)
    up20_pct = round(sum(1 for v in rets if v > 20) / total * 100, 2)
    down20_pct = round(sum(1 for v in rets if v < -20) / total * 100, 2)

    data = {
        'ok': True,
        'window': window,
        'latest_date': latest_date,
        'base_date': base_date,
        'total': total,
        'median': median,
        'positive_pct': positive_pct,
        'up20_pct': up20_pct,
        'down20_pct': down20_pct,
        'bins': bins,
    }
    _RET_DIST_CACHE['ck'] = ck
    _RET_DIST_CACHE['data'] = data
    return jsonify(data)


@app.route('/api/market_overview_metrics_dates')
def api_market_overview_metrics_dates():
    """功能：返回指标快照表中已有数据的交易日列表（降序，最多120个），供日期选择框限定范围。

    方法：GET
    参数：无
    返回：JSON {dates}"""
    conn = get_mysql_connection()
    if not conn:
        return jsonify({'dates': []})
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT DISTINCT trade_date FROM market_overview_metric_daily_t "
            "ORDER BY trade_date DESC LIMIT 120")
        dates = [str(r['trade_date']) for r in cur.fetchall()]
        cur.close()
    finally:
        close_connection(conn)
    return jsonify({'dates': dates})


@app.route('/api/market_overview_metric_history')
def api_market_overview_metric_history():
    """功能：返回单个指标最近 N 个交易日的历史值（指标行点击展开走势图用）。

    方法：GET
    参数：query/body 参数 key、days
    返回：JSON {key, name, unit, points, error}

    参数：query/body 参数 key、days"""
    key = (request.args.get('key') or '').strip()
    if not re.fullmatch(r'[A-C]\d', key):
        return jsonify({'error': '指标编号不合法'}), 400
    try:
        days = min(max(int(request.args.get('days', 60)), 1), 250)
    except (TypeError, ValueError):
        days = 60

    conn = get_mysql_connection()
    if not conn:
        return jsonify({'error': '数据库连接失败'}), 500
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT trade_date, metric_name, metric_unit, metric_value, metric_status "
            "FROM market_overview_metric_daily_t WHERE metric_key = %s "
            "ORDER BY trade_date DESC LIMIT %s", (key, days))
        rows = list(reversed(cur.fetchall()))
        cur.close()
    finally:
        close_connection(conn)
    if not rows:
        return jsonify({'error': f'{key} 暂无历史数据'}), 404
    points = [{
        'trade_date': str(r['trade_date']),
        'value': float(r['metric_value']) if r['metric_value'] is not None else None,
        'status': r['metric_status'] or 'ok',
    } for r in rows]
    return jsonify({
        'key': key,
        'name': rows[-1]['metric_name'],
        'unit': rows[-1]['metric_unit'] or '',
        'points': points,
    })


# 大盘指标概览刷新（后台运行 report_market_overview_metrix.py）
_MARKET_OVERVIEW_SCRIPT = 'report_market_overview_metrix.py'
_market_overview_state = {'status': 'idle'}
_market_overview_lock = threading.Lock()


def _reap_market_overview_process(proc, started):
    rc = proc.wait()
    ended = datetime.now()
    with _market_overview_lock:
        _market_overview_state.update(
            status='success' if rc == 0 else 'failed',
            end=ended.strftime('%Y-%m-%d %H:%M:%S'), rc=rc,
            duration=round((ended - started).total_seconds(), 1))


@app.route('/api/market_overview_refresh', methods=['POST'])
def api_market_overview_refresh():
    """功能：立即刷新大盘指标体系：后台运行 report_market_overview_metrix.py 重算数据。

    方法：POST
    参数：无
    返回：JSON {ok, state, error}"""
    with _market_overview_lock:
        if _market_overview_state.get('status') == 'running':
            return jsonify({'error': '数据正在计算中，请勿重复触发',
                            'state': dict(_market_overview_state)}), 409
        script_path = os.path.join(BASE_DIR, _MARKET_OVERVIEW_SCRIPT)
        if not os.path.isfile(script_path):
            return jsonify({'error': '脚本不存在'}), 404
        started = datetime.now()
        try:
            proc = subprocess.Popen([sys.executable, script_path], cwd=BASE_DIR)
        except OSError as e:
            return jsonify({'error': f'启动失败: {e}'}), 500
        _market_overview_state.update(status='running',
                                      start=started.strftime('%Y-%m-%d %H:%M:%S'),
                                      end=None, rc=None, duration=None, pid=proc.pid)
    threading.Thread(target=_reap_market_overview_process, args=(proc, started), daemon=True).start()
    return jsonify({'ok': True, 'state': dict(_market_overview_state)}), 202


@app.route('/api/market_overview_refresh_status')
def api_market_overview_refresh_status():
    """功能：查询大盘指标体系计算状态。

    方法：GET
    参数：无
    返回：JSON（结构见实现说明）"""
    with _market_overview_lock:
        return jsonify(dict(_market_overview_state))


@app.route('/api/mri_data')
def api_mri_data():
    """功能：返回 MRI 风险指数数据 JSON（由 report_market_risk_metrix.py 生成到 pages/mri_data.json）。

    方法：GET
    参数：无
    返回：JSON {error}；JSON（结构见实现说明）"""
    path = os.path.join(PAGE_DIR, 'mri_data.json')
    if not os.path.exists(path):
        return jsonify({'error': '数据尚未生成，请先点击「重新生成报告」'}), 404
    with open(path, encoding='utf-8') as f:
        return jsonify(json.load(f))


# MRI 报告重新生成（单任务，复用手动执行状态管理）
_MRI_SCRIPT = 'report_market_risk_metrix.py'
_mri_state = {'status': 'idle'}  # idle | running | success | failed
_mri_lock = threading.Lock()


def _reap_mri_process(proc, started):
    rc = proc.wait()
    ended = datetime.now()
    with _mri_lock:
        _mri_state.update(status='success' if rc == 0 else 'failed',
                          end=ended.strftime('%Y-%m-%d %H:%M:%S'), rc=rc,
                          duration=round((ended - started).total_seconds(), 1))


@app.route('/api/mri_regenerate', methods=['POST'])
def api_mri_regenerate():
    """功能：后台重新生成 MRI 报告（运行 report_market_risk_metrix.py）。

    方法：POST
    参数：无
    返回：JSON {ok, state, error}"""
    with _mri_lock:
        if _mri_state.get('status') == 'running':
            return jsonify({'error': '报告正在生成中，请勿重复触发',
                            'state': dict(_mri_state)}), 409
        script_path = os.path.join(BASE_DIR, _MRI_SCRIPT)
        if not os.path.isfile(script_path):
            return jsonify({'error': '脚本不存在'}), 404
        started = datetime.now()
        try:
            proc = subprocess.Popen([sys.executable, script_path], cwd=BASE_DIR)
        except OSError as e:
            return jsonify({'error': f'启动失败: {e}'}), 500
        _mri_state.update(status='running', start=started.strftime('%Y-%m-%d %H:%M:%S'),
                          end=None, rc=None, duration=None, pid=proc.pid)
    threading.Thread(target=_reap_mri_process, args=(proc, started), daemon=True).start()
    return jsonify({'ok': True, 'state': dict(_mri_state)}), 202


@app.route('/api/mri_status')
def api_mri_status():
    """功能：查询 MRI 报告生成状态。

    方法：GET
    参数：无
    返回：JSON（结构见实现说明）"""
    with _mri_lock:
        return jsonify(dict(_mri_state))


# ---------------------------------------------------------------------------
# 定时任务运行监控：日志解析+数据库写入逻辑在 monitor_run_daily_tasks_complete.py
# ---------------------------------------------------------------------------

# 手动执行的在途/最近状态（进程内存保存，Flask 重启后重置）
_manual_state = {}   # {脚本名: {status,start,end,rc,duration,log,pid}}
_manual_lock = threading.Lock()

# ---------------------------------------------------------------------------
# 跨进程文件锁：防止多个 Flask 进程/并发请求同时启动同一脚本
# （文件锁比 threading.Lock 强，能跨进程防重）
# ---------------------------------------------------------------------------
_TASK_LOCK_DIR = tempfile.gettempdir()
_task_lock_fds = {}   # {脚本名: 文件描述符}

def _acquire_task_lock(script):
    """为脚本获取跨进程文件锁（非阻塞）。获取成功返回 True，锁已被持有返回 False。"""
    lock_path = os.path.join(_TASK_LOCK_DIR, f'myfirstqt_task_{script}.lock')
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        _lock_fd(fd)
    except (IOError, OSError):
        os.close(fd)
        return False
    _task_lock_fds[script] = fd
    os.ftruncate(fd, 0)
    os.write(fd, f'{os.getpid()}\n{datetime.now()}\n'.encode())
    os.lseek(fd, 0, os.SEEK_SET)
    return True

def _release_task_lock(script):
    """释放脚本的跨进程文件锁。"""
    fd = _task_lock_fds.pop(script, None)
    if fd is not None:
        try:
            _lock_fd(fd, unlock=True)
            os.close(fd)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 全局并发名额：限制本进程能同时拉起的"用户触发"子进程数量，
# 防止脚本批量触发/连点把 CPU、内存与数据库连接打满（可用环境变量调整）。
# ---------------------------------------------------------------------------
_MAX_RUNNING_CHILDREN = max(1, int(os.environ.get('MAX_RUNNING_CHILDREN', '4')))
_MAX_SCRIPTS_PER_REQUEST = 10      # 单次接口最多启动的脚本数
_MAX_SCRIPT_ARGS = 20              # 单个脚本最多允许的附加命令行参数个数
_SCRIPT_ARG_KEY_RE = re.compile(r'^[a-z][a-z0-9_-]{0,20}$')
_SCRIPT_ARG_VALUE_MAX = 200        # 单个参数值最大长度
_child_slots = threading.BoundedSemaphore(_MAX_RUNNING_CHILDREN)


def _acquire_child_slot():
    """尝试占用一个"同时在跑的子进程"名额（非阻塞）。成功返回 True。"""
    return _child_slots.acquire(blocking=False)


def _release_child_slot():
    """归还并发名额；未持有名额时重复归还不报错。"""
    try:
        _child_slots.release()
    except ValueError:
        pass


def _manual_snapshot(script):
    """手动执行状态：优先取本进程内存态，缺失时回落到 task_run_log_t 的最近记录。

    内存态只存在于启动该任务的 Flask 进程内，Flask 重启或多进程部署后会丢失；
    回落到数据库可保证页面显示的手动执行结果与真实执行记录一致。
    """
    st = _manual_state.get(script)
    if st:
        return {k: v for k, v in st.items() if k != 'proc'}
    return _manual_snapshot_from_db(script)


# 手动执行状态回落查询缓存：{脚本名: (缓存时间戳, 快照)}，避免页面轮询时反复查库
_manual_snapshot_cache = {}
_MANUAL_SNAPSHOT_TTL = 10   # 秒


def _manual_snapshot_from_db(script):
    now = time.time()
    cached = _manual_snapshot_cache.get(script)
    if cached and now - cached[0] < _MANUAL_SNAPSHOT_TTL:
        return cached[1]

    snap = None
    conn = None
    try:
        conn = get_mysql_connection()
        if conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    "SELECT status, start_time, end_time, duration_sec, detail_log "
                    "FROM task_run_log_t "
                    "WHERE script_name = %s AND source IN ('manual','strategy') "
                    "  AND start_time >= %s "
                    "ORDER BY start_time DESC LIMIT 1",
                    (script, datetime.now().strftime('%Y-%m-%d 00:00:00')))
                row = cursor.fetchone()
            if row and row.get('start_time'):
                status = row['status']
                # 记录仍是 running 但本进程并未跟踪该任务：说明启动它的进程已退出
                if status == 'running':
                    status = 'aborted'
                snap = {
                    'status': status,
                    'start': row['start_time'].strftime('%Y-%m-%d %H:%M:%S'),
                    'end': row['end_time'].strftime('%Y-%m-%d %H:%M:%S') if row['end_time'] else None,
                    'duration': (float(row['duration_sec'])
                                 if row['duration_sec'] is not None else None),
                    'rc': None,
                    'log': row['detail_log'],
                }
    except Exception:
        snap = None
    finally:
        if conn:
            try:
                close_connection(conn)
            except Exception:
                pass

    _manual_snapshot_cache[script] = (now, snap)
    return snap


def _reap_manual_process(script, proc, started, log_fp,
                         source='manual', biz_date=None):
    """后台等待子进程结束并回写状态。

    source/biz_date 透传给 write_manual_run_log：
      source='strategy' 时 run_id 取自进程启动时生成的 state['run_id']，
      保证 running→success 两次写入命中同一行。
    跨进程文件锁在本函数退出时释放：手动单任务/批量任务在整个运行期间持锁，
    保证同一脚本不会被两个进程同时执行（选股任务在启动后已释放，重复释放为空操作）。
    """
    try:
        rc = proc.wait()
        log_fp.close()
        ended = datetime.now()
        status = 'success' if rc == 0 else 'failed'
        end_str = ended.strftime('%Y-%m-%d %H:%M:%S')
        duration = round((ended - started).total_seconds(), 1)
        with _manual_lock:
            st = _manual_state.get(script)
            if st:
                st.update(status=status, end=end_str, rc=rc, duration=duration)
                # 写入 task_run_log_t
                try:
                    write_manual_run_log(script, status,
                                         st.get('start'), end_str, duration,
                                         rc=rc, log=st.get('log'),
                                         source=source, biz_date=biz_date,
                                         run_id=st.get('run_id'))
                except Exception:
                    pass
    finally:
        _release_task_lock(script)
        _release_child_slot()


@app.route('/api/cron_tasks')
def api_cron_tasks():
    """功能：例行任务全量清单+当天运行状态（实时读 cron_logs，可轮询），并附带手动执行状态。

    方法：GET
    参数：无（任务清单与当天状态由后端实时组装）
    返回：JSON（含 log_dir_exists/has_run/tasks 等字段）

    解析以 run_daily_stock_tasks.py 全量任务清单为骨架：已运行的填充状态，
        未运行的 status=pending（待运行），保证页面初始化即展示所有例行任务。
        有运行日志时将结果写入 task_run_log_t 表持久化（仅已运行任务）。"""
    data = parse_cron_run()
    if data is None:
        data = {'log_dir_exists': False, 'has_run': False, 'tasks': [],
                'summary': {'total': 0, 'success': 0, 'failed': 0,
                            'running': 0, 'retrying': 0, 'aborted': 0, 'pending': 0}}
    for task in data.get('tasks', []):
        task['manual'] = _manual_snapshot(task['name'])
    if data.get('has_run'):
        try:
            write_run_log(data)
        except Exception:
            pass
        try:
            # 已中断的历史批次不再在 task_run_log_t 里残留 running。
            # 是否收尾以「运行标记（pid+心跳）」为准，而不是页面解析出的批次状态：
            # 解析不到 run_id 时曾传入 None，会把此刻真正在跑的批次一并改成 aborted。
            close_stale_runs(alive_run_id())
        except Exception:
            pass
    return jsonify(data)



# ---- 例行任务定时执行时间（跨平台：macOS launchd / Linux crontab / Windows schtasks） ----
import module_cron_schedule


@app.route('/api/cron_schedule', methods=['GET', 'POST'])
def api_cron_schedule():
    """功能：读取/修改例行任务的定时执行时间（只改小时与分钟，周一至周五保持不变）。

    方法：GET / POST
    参数：query/body 参数 hour、minute
    返回：JSON {ok, hour, minute, reload, platform, error}；JSON（结构见实现说明）

    GET  返回当前生效的 hour / minute / weekdays / platform；
        POST {"hour": 9, "minute": 30} 按当前平台写回调度配置并重载，立即生效。
        平台由 module_cron_schedule 自动识别：
          macOS -> launchd plist；Linux -> crontab；Windows -> schtasks。"""
    if request.method == 'GET':
        try:
            info = module_cron_schedule.read_schedule()
        except FileNotFoundError as e:
            return jsonify({'error': str(e)}), 404
        except Exception as e:
            return jsonify({'error': '读取定时任务配置失败：%s' % e}), 500
        info['ok'] = True
        return jsonify(info)

    payload = request.get_json(silent=True) or {}
    try:
        hour = int(payload.get('hour'))
        minute = int(payload.get('minute'))
    except (TypeError, ValueError):
        return jsonify({'error': '小时和分钟必须为整数'}), 400
    if not 0 <= hour <= 23:
        return jsonify({'error': '小时需在 0-23 之间'}), 400
    if not 0 <= minute <= 59:
        return jsonify({'error': '分钟需在 0-59 之间'}), 400

    try:
        reload_ok, platform = module_cron_schedule.write_schedule(hour, minute)
    except FileNotFoundError as e:
        return jsonify({'error': str(e)}), 404
    except Exception as e:
        return jsonify({'error': '写入定时任务配置失败：%s' % e}), 500
    return jsonify({'ok': True, 'hour': hour, 'minute': minute,
                    'reload': reload_ok, 'platform': platform})


@app.route('/api/cron_run', methods=['POST'])
def api_cron_run():
    """功能：手动触发单个任务脚本：后台执行，输出重定向到 manual_logs/。

    方法：POST
    参数：query/body 参数 script、start_date、end_date
    返回：JSON {ok, state, error}

    可选 start_date / end_date（YYYYMMDD），作为命令行参数传给脚本。"""
    payload = request.get_json(silent=True) or {}
    script = (payload.get('script') or '').strip()
    if not re.fullmatch(r'[A-Za-z0-9_]+\.py', script):
        return jsonify({'error': '任务名不合法'}), 400
    if script not in get_allowed_scripts():
        return jsonify({'error': '该脚本不在每日定时任务清单中，禁止执行'}), 403
    script_path = os.path.join(BASE_DIR, script)
    if not os.path.isfile(script_path):
        return jsonify({'error': '任务脚本不存在'}), 404

    # 可选日期参数（YYYYMMDD 格式校验）
    start_date = (payload.get('start_date') or '').strip()
    end_date = (payload.get('end_date') or '').strip()
    cmd_args = []
    if start_date:
        if not re.fullmatch(r'\d{8}', start_date):
            return jsonify({'error': 'start_date 格式应为 YYYYMMDD'}), 400
        cmd_args.append(start_date)
    if end_date:
        if not re.fullmatch(r'\d{8}', end_date):
            return jsonify({'error': 'end_date 格式应为 YYYYMMDD'}), 400
        if start_date and end_date < start_date:
            return jsonify({'error': '结束日期不能早于开始日期'}), 400
        if not start_date:
            cmd_args.append(end_date)  # 只传了一个日期
        else:
            cmd_args.append(end_date)

    # 与定时编排互斥：编排脚本正在跑时拒绝手动单任务，避免同一脚本被两个进程同时写库
    if cron_run_in_progress():
        return jsonify({'error': '定时编排任务正在执行中，请等本轮结束后再手动运行'}), 409

    # 跨进程文件锁：整个运行期间持有，由 _reap_manual_process 在子进程结束后释放
    if not _acquire_task_lock(script):
        return jsonify({'error': '该任务正在执行中（被并发锁拦截）'}), 409

    # 全局并发名额：同时在跑的用户触发子进程已达上限时拒绝，避免打满 CPU/数据库连接
    if not _acquire_child_slot():
        _release_task_lock(script)
        return jsonify({'error': '系统并发任务已达上限（%d 个），请稍后再试'
                                 % _MAX_RUNNING_CHILDREN}), 429

    try:
        with _manual_lock:
            current = _manual_state.get(script)
            if current and current.get('status') == 'running':
                _release_task_lock(script)
                _release_child_slot()
                return jsonify({'error': '该任务正在执行中，请勿重复触发',
                                'state': {k: v for k, v in current.items() if k != 'proc'}}), 409

            os.makedirs(MANUAL_LOG_DIR, exist_ok=True)
            started = datetime.now()
            log_name = 'manual_%s_%s.log' % (script[:-3], started.strftime('%Y%m%d_%H%M%S'))
            log_fp = open(os.path.join(MANUAL_LOG_DIR, log_name), 'a', encoding='utf-8')
            try:
                proc = subprocess.Popen([sys.executable, script_path] + cmd_args,
                                        cwd=BASE_DIR,
                                        stdout=log_fp, stderr=subprocess.STDOUT)
            except OSError as e:
                log_fp.close()
                _release_task_lock(script)
                _release_child_slot()
                return jsonify({'error': f'任务启动失败: {e}'}), 500

            state = {'status': 'running', 'start': started.strftime('%Y-%m-%d %H:%M:%S'),
                     'end': None, 'rc': None, 'duration': None,
                     'log': log_name, 'pid': proc.pid}
            _manual_state[script] = state
    except Exception:
        _release_task_lock(script)
        _release_child_slot()
        raise

    threading.Thread(target=_reap_manual_process,
                     args=(script, proc, started, log_fp), daemon=True).start()
    # 写入 running 状态到 task_run_log_t
    try:
        write_manual_run_log(script, 'running', state['start'], None, None, log=log_name)
    except Exception:
        pass
    return jsonify({'ok': True, 'state': state}), 202


@app.route('/api/cron_run_batch', methods=['POST'])
def api_cron_run_batch():
    """功能：批量手动触发多个任务脚本：逐个在后台执行，返回每个脚本的启动结果。

    方法：POST
    参数：query/body 参数 scripts、start_date、end_date
    返回：JSON {results, error}

    请求体：{scripts: ['a.py', 'b.py'], start_date?: 'YYYYMMDD', end_date?: 'YYYYMMDD'}
        响应：{results: [{script, ok, state?, error?}]}"""
    payload = request.get_json(silent=True) or {}
    scripts = payload.get('scripts') or []
    if not isinstance(scripts, list) or not scripts:
        return jsonify({'error': 'scripts 参数不能为空'}), 400
    if len(scripts) > _MAX_SCRIPTS_PER_REQUEST:
        return jsonify({'error': '单次最多启动 %d 个脚本' % _MAX_SCRIPTS_PER_REQUEST}), 400

    allowed = get_allowed_scripts()
    start_date = (payload.get('start_date') or '').strip()
    end_date = (payload.get('end_date') or '').strip()
    cmd_args = []
    if start_date:
        if not re.fullmatch(r'\d{8}', start_date):
            return jsonify({'error': 'start_date 格式应为 YYYYMMDD'}), 400
        cmd_args.append(start_date)
    if end_date:
        if not re.fullmatch(r'\d{8}', end_date):
            return jsonify({'error': 'end_date 格式应为 YYYYMMDD'}), 400
        if start_date and end_date < start_date:
            return jsonify({'error': '结束日期不能早于开始日期'}), 400
        cmd_args.append(end_date)

    # 与定时编排互斥：编排脚本正在跑时整批拒绝，避免同一脚本被两个进程同时写库
    if cron_run_in_progress():
        return jsonify({'error': '定时编排任务正在执行中，请等本轮结束后再批量运行'}), 409

    results = []
    for script in scripts:
        script = (script or '').strip()
        if not re.fullmatch(r'[A-Za-z0-9_]+\.py', script):
            results.append({'script': script, 'ok': False, 'error': '任务名不合法'})
            continue
        if script not in allowed:
            results.append({'script': script, 'ok': False, 'error': '不在定时任务清单中'})
            continue
        script_path = os.path.join(BASE_DIR, script)
        if not os.path.isfile(script_path):
            results.append({'script': script, 'ok': False, 'error': '脚本不存在'})
            continue

        # 跨进程文件锁：整个运行期间持有，由 _reap_manual_process 在子进程结束后释放
        if not _acquire_task_lock(script):
            results.append({'script': script, 'ok': False,
                            'error': '正在执行中（被并发锁拦截）'})
            continue

        # 全局并发名额：已满时跳过该脚本，避免一次批量把机器打满
        if not _acquire_child_slot():
            _release_task_lock(script)
            results.append({'script': script, 'ok': False,
                            'error': '系统并发任务已达上限（%d 个），已跳过'
                                     % _MAX_RUNNING_CHILDREN})
            continue

        try:
            with _manual_lock:
                current = _manual_state.get(script)
                if current and current.get('status') == 'running':
                    _release_task_lock(script)
                    _release_child_slot()
                    results.append({'script': script, 'ok': False,
                                    'error': '正在执行中，已跳过',
                                    'state': {k: v for k, v in current.items() if k != 'proc'}})
                    continue

                os.makedirs(MANUAL_LOG_DIR, exist_ok=True)
                started = datetime.now()
                log_name = 'manual_%s_%s.log' % (script[:-3], started.strftime('%Y%m%d_%H%M%S'))
                log_fp = open(os.path.join(MANUAL_LOG_DIR, log_name), 'a', encoding='utf-8')
                try:
                    proc = subprocess.Popen([sys.executable, script_path] + cmd_args,
                                            cwd=BASE_DIR,
                                            stdout=log_fp, stderr=subprocess.STDOUT)
                except OSError as e:
                    log_fp.close()
                    _release_task_lock(script)
                    _release_child_slot()
                    results.append({'script': script, 'ok': False, 'error': f'启动失败: {e}'})
                    continue

                state = {'status': 'running', 'start': started.strftime('%Y-%m-%d %H:%M:%S'),
                         'end': None, 'rc': None, 'duration': None,
                         'log': log_name, 'pid': proc.pid}
                _manual_state[script] = state
        except Exception as e:
            _release_task_lock(script)
            _release_child_slot()
            results.append({'script': script, 'ok': False, 'error': f'启动失败: {e}'})
            continue

        threading.Thread(target=_reap_manual_process,
                         args=(script, proc, started, log_fp), daemon=True).start()
        # 写入 running 状态到 task_run_log_t
        try:
            write_manual_run_log(script, 'running', state['start'], None, None, log=log_name)
        except Exception:
            pass
        results.append({'script': script, 'ok': True, 'state': state})

    return jsonify({'results': results}), 202


# ---------------------------------------------------------------------------
# 整体单次执行：run_daily_stock_tasks.py（35 步全流程编排，等同定时调度手动跑一次）
# ---------------------------------------------------------------------------

_RUN_ALL_SCRIPT = 'run_daily_stock_tasks.py'
_run_all_state = {'status': 'idle'}   # idle | running | success | failed
_run_all_lock = threading.Lock()


def _reap_run_all_process(proc, started, log_fp):
    """后台等待全量编排脚本结束并回写状态。"""
    rc = proc.wait()
    log_fp.close()
    ended = datetime.now()
    with _run_all_lock:
        # rc=3 是编排脚本的“跳过”退出码（上一轮仍在运行），既不是成功也不是失败
        _run_all_state.update(status=('skipped' if rc == 3 else
                                      ('success' if rc == 0 else 'failed')),
                              end=ended.strftime('%Y-%m-%d %H:%M:%S'), rc=rc,
                              duration=round((ended - started).total_seconds(), 1))


@app.route('/api/cron_run_all', methods=['POST'])
def api_cron_run_all():
    """功能：后台整体单次执行 run_daily_stock_tasks.py（35 步全流程）。

    方法：POST
    参数：无
    返回：JSON {ok, state, error}

    编排脚本自身将各步骤日志写入 cron_logs/；
        包装层 stdout（编排日志输出）额外落盘到 manual_logs/ 便于在线查看。"""
    with _run_all_lock:
        if _run_all_state.get('status') == 'running':
            return jsonify({'error': '全量任务正在执行中，请勿重复触发',
                            'state': dict(_run_all_state)}), 409
        # 内存态会随 Flask 重启丢失：以编排脚本的进程标记为准再判一次，
        # 避免定时调度正在跑时又从页面点一次，两轮并发互相删日志、抢数据库
        if cron_run_in_progress():
            return jsonify({'error': '定时调度的全量任务正在进行中（进程仍在运行），请勿重复触发',
                            'state': dict(_run_all_state)}), 409
        script_path = os.path.join(BASE_DIR, _RUN_ALL_SCRIPT)
        if not os.path.isfile(script_path):
            return jsonify({'error': '编排脚本不存在'}), 404
        # 用虚拟环境解释器直接运行 .py 编排，不依赖 bash（Windows 无需 Git Bash）
        py_exe = _VENV_PY if os.path.isfile(_VENV_PY) else sys.executable

        os.makedirs(MANUAL_LOG_DIR, exist_ok=True)
        started = datetime.now()
        log_name = 'manual_run_all_%s.log' % started.strftime('%Y%m%d_%H%M%S')
        log_fp = open(os.path.join(MANUAL_LOG_DIR, log_name), 'a', encoding='utf-8')
        try:
            proc = subprocess.Popen([py_exe, script_path],
                                    cwd=BASE_DIR, stdout=log_fp, stderr=subprocess.STDOUT)
        except OSError as e:
            log_fp.close()
            return jsonify({'error': f'启动失败: {e}'}), 500
        _run_all_state.clear()
        _run_all_state.update(status='running',
                              start=started.strftime('%Y-%m-%d %H:%M:%S'),
                              end=None, rc=None, duration=None,
                              log=log_name, pid=proc.pid)

    threading.Thread(target=_reap_run_all_process,
                     args=(proc, started, log_fp), daemon=True).start()
    return jsonify({'ok': True, 'state': dict(_run_all_state)}), 202


@app.route('/api/cron_run_all_status')
def api_cron_run_all_status():
    """功能：查询全量编排脚本的执行状态。

    方法：GET
    参数：无
    返回：JSON（结构见实现说明）"""
    with _run_all_lock:
        return jsonify(dict(_run_all_state))


# ---------------------------------------------------------------------------
# 历史数据初始化：可视化调用 backfill_history_data.py 回补历史数据
#   - /backfill                 页面
#   - /api/backfill/plan        POST：以 --dry-run 生成执行计划并返回文本
#   - /api/backfill/run         POST：后台启动回补（单实例）
#   - /api/backfill/status      GET：查询当前任务状态
#   - /api/backfill/cancel      POST：取消正在运行的任务
#   - /api/backfill/logs        GET：列出最近的回补日志文件
#   日志写入 manual_logs/manual_backfill_*.log，复用 /api/cron_log 读取
# ---------------------------------------------------------------------------
_BACKFILL_SCRIPT = 'backfill_history_data.py'
_backfill_state = {'status': 'idle'}   # idle | running | success | failed | cancelled
_backfill_lock = threading.Lock()
_backfill_date_re = re.compile(r'^\d{8}$')
_backfill_name_re = re.compile(r'^[A-Za-z0-9_.-]+$')
_backfill_log_re = re.compile(r'^manual_backfill_\d{8}_\d{6}\.log$')


def _backfill_python():
    """选择执行回补脚本的解释器：优先项目 venv，否则当前解释器。"""
    if os.path.exists(_VENV_PY):
        return _VENV_PY
    return sys.executable


def _backfill_parse_params(data):
    """从 JSON 请求体解析并校验回补参数，返回 (params_dict, error_msg)。"""
    data = data or {}

    def s(k):
        return (data.get(k) or '').strip()

    start = s('start')
    end = s('end')
    if start and not _backfill_date_re.match(start):
        return None, '开始日期格式应为 YYYYMMDD'
    if end and not _backfill_date_re.match(end):
        return None, '结束日期格式应为 YYYYMMDD'
    if start and end and start > end:
        return None, '开始日期不能晚于结束日期'

    def parse_int(key, default, label):
        raw = data.get(key)
        if raw is None or raw == '':
            return default, None
        try:
            val = int(raw)
        except (TypeError, ValueError):
            return None, '%s必须为整数' % label
        return val, None

    # 兼容旧调用：传了 days 则作为全局天数覆盖三组；否则按分组默认值
    days, err = parse_int('days', None, '回补天数')
    if err:
        return None, err
    if days is not None and days < 1:
        return None, '回补天数必须 >= 1'

    long_days, err = parse_int('long_days', 200, '长期天数')
    if err:
        return None, err
    mid_days, err = parse_int('mid_days', 30, '中期天数')
    if err:
        return None, err
    short_days, err = parse_int('short_days', 3, '短期天数')
    if err:
        return None, err
    for label, val in (('长期天数', long_days), ('中期天数', mid_days), ('短期天数', short_days)):
        if val < 1:
            return None, '%s必须 >= 1' % label

    try:
        timeout = int(data.get('timeout', 0))
    except (TypeError, ValueError):
        return None, '单步超时必须为整数'
    if timeout < 0:
        return None, '单步超时不能为负数'

    only = s('only')
    skip = s('skip')
    for label, val in (('仅执行脚本', only), ('跳过脚本', skip)):
        for tok in val.split(','):
            tok = tok.strip()
            if tok and not _backfill_name_re.match(tok):
                return None, '%s含非法字符：%s' % (label, tok)

    return {
        'start': start, 'end': end, 'days': days,
        'long_days': long_days, 'mid_days': mid_days, 'short_days': short_days,
        'trade_days': bool(data.get('trade_days')),
        'only': only, 'skip': skip,
        'fail_fast': bool(data.get('fail_fast')),
        'timeout': timeout,
    }, None


def _backfill_build_cmd(params, dry_run):
    """根据参数构造 backfill_history_data.py 的命令行参数列表。"""
    cmd = [_backfill_python(), os.path.join(BASE_DIR, _BACKFILL_SCRIPT)]
    if params['start']:
        cmd += ['--start', params['start']]
    if params['end']:
        cmd += ['--end', params['end']]
    if params.get('days'):
        cmd += ['--days', str(params['days'])]
    else:
        cmd += ['--long-days', str(params['long_days']),
                '--mid-days', str(params['mid_days']),
                '--short-days', str(params['short_days'])]
    if params['trade_days']:
        cmd += ['--trade-days']
    if params['only']:
        cmd += ['--only', params['only']]
    if params['skip']:
        cmd += ['--skip', params['skip']]
    if params['fail_fast']:
        cmd += ['--fail-fast']
    cmd += ['--timeout', str(params['timeout'])]
    if dry_run:
        cmd += ['--dry-run']
    return cmd


def _backfill_public_state():
    """返回不含 proc 句柄的状态快照（可 JSON 序列化）。"""
    with _backfill_lock:
        return {k: v for k, v in _backfill_state.items() if k != 'proc'}


def _reap_backfill_process(started, log_fp):
    """后台等待回补脚本结束并回写状态。"""
    with _backfill_lock:
        proc = _backfill_state.get('proc')
    rc = None
    if proc is not None:
        rc = proc.wait()
    try:
        log_fp.close()
    except OSError:
        pass
    ended = datetime.now()
    with _backfill_lock:
        if _backfill_state.get('status') == 'cancelled':
            status = 'cancelled'
        else:
            status = 'success' if rc == 0 else 'failed'
        _backfill_state.update(
            status=status,
            end=ended.strftime('%Y-%m-%d %H:%M:%S'),
            rc=rc,
            duration=round((ended - started).total_seconds(), 1),
        )
        _backfill_state.pop('proc', None)


@app.route('/api/backfill/plan', methods=['POST'])
def api_backfill_plan():
    """功能：试运行预览：以 --dry-run 执行回补脚本，返回执行计划文本。

    方法：POST
    参数：body 参数（backfill_history_data.py 的命令行参数，见 _backfill_parse_params）
    返回：JSON {ok, cmd, output, rc} / {error}"""
    params, err = _backfill_parse_params(request.get_json(silent=True))
    if err:
        return jsonify({'error': err}), 400
    cmd = _backfill_build_cmd(params, dry_run=True)
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              encoding='utf-8', timeout=60, cwd=BASE_DIR)
    except subprocess.TimeoutExpired:
        return jsonify({'error': '生成执行计划超时'}), 504
    except OSError as e:
        return jsonify({'error': '启动失败: %s' % e}), 500
    out = proc.stdout or ''
    if proc.stderr:
        out += '\n[stderr]\n' + proc.stderr
    return jsonify({'ok': True, 'cmd': cmd[1:], 'output': out,
                    'rc': proc.returncode})


@app.route('/api/backfill/run', methods=['POST'])
def api_backfill_run():
    """功能：后台启动历史数据回补（单实例：同时只允许一个回补任务）。

    方法：POST
    参数：body 参数（同 /api/backfill/plan，见 _backfill_parse_params）
    返回：JSON {ok, state} / {error} / {error, state}"""
    params, err = _backfill_parse_params(request.get_json(silent=True))
    if err:
        return jsonify({'error': err}), 400
    script_path = os.path.join(BASE_DIR, _BACKFILL_SCRIPT)
    if not os.path.isfile(script_path):
        return jsonify({'error': '回补脚本不存在'}), 404

    with _backfill_lock:
        if _backfill_state.get('status') == 'running':
            return jsonify({'error': '已有回补任务正在执行，请勿重复触发',
                            'state': _backfill_public_state()}), 409
        os.makedirs(MANUAL_LOG_DIR, exist_ok=True)
        started = datetime.now()
        log_name = 'manual_backfill_%s.log' % started.strftime('%Y%m%d_%H%M%S')
        log_fp = open(os.path.join(MANUAL_LOG_DIR, log_name), 'a', encoding='utf-8')
        cmd = _backfill_build_cmd(params, dry_run=False)
        try:
            proc = subprocess.Popen(cmd, cwd=BASE_DIR,
                                    stdout=log_fp, stderr=subprocess.STDOUT)
        except OSError as e:
            log_fp.close()
            return jsonify({'error': '启动失败: %s' % e}), 500
        _backfill_state.clear()
        _backfill_state.update(
            status='running',
            start=started.strftime('%Y-%m-%d %H:%M:%S'),
            end=None, rc=None, duration=None,
            log=log_name, pid=proc.pid,
            params={k: params[k] for k in
                    ('start', 'end', 'days', 'long_days', 'mid_days',
                     'short_days', 'trade_days',
                     'only', 'skip', 'fail_fast', 'timeout')},
            proc=proc,
        )
    threading.Thread(target=_reap_backfill_process,
                     args=(started, log_fp), daemon=True).start()
    return jsonify({'ok': True, 'state': _backfill_public_state()}), 202


@app.route('/api/backfill/status')
def api_backfill_status():
    """功能：查询当前回补任务状态。

    方法：GET
    参数：无
    返回：JSON（结构见实现说明）"""
    return jsonify(_backfill_public_state())


@app.route('/api/backfill/cancel', methods=['POST'])
def api_backfill_cancel():
    """功能：取消正在运行的回补任务。

    方法：POST
    参数：无
    返回：JSON {ok, message, error}"""
    with _backfill_lock:
        proc = _backfill_state.get('proc')
        if _backfill_state.get('status') != 'running' or proc is None:
            return jsonify({'ok': False, 'error': '没有正在运行的回补任务'}), 404
        _backfill_state['status'] = 'cancelled'
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
    except OSError:
        pass
    return jsonify({'ok': True, 'message': '已发送取消请求'})


@app.route('/api/backfill/logs')
def api_backfill_logs():
    """功能：列出最近的回补日志文件（manual_logs/manual_backfill_*.log）。

    方法：GET
    参数：无
    返回：JSON {logs}"""
    items = []
    try:
        for name in os.listdir(MANUAL_LOG_DIR):
            if not _backfill_log_re.match(name):
                continue
            path = os.path.join(MANUAL_LOG_DIR, name)
            try:
                st = os.stat(path)
            except OSError:
                continue
            items.append({
                'file': name,
                'mtime': datetime.fromtimestamp(st.st_mtime)
                    .strftime('%Y-%m-%d %H:%M:%S'),
                'size': st.st_size,
            })
    except OSError:
        pass
    items.sort(key=lambda x: x['file'], reverse=True)
    return jsonify({'logs': items[:50]})


# ---------------------------------------------------------------------------
# 选股策略手动执行（独立于 cron 任务清单，按 select_*.py 文件系统扫描）
# ---------------------------------------------------------------------------

@app.route('/api/strategies_run', methods=['POST'])
def api_strategies_run():
    """功能：批量手动执行选股策略脚本：逐个在后台执行，返回每个脚本的启动结果。

    方法：POST
    参数：query/body 参数 scripts、target_date、scripts_args
    返回：JSON {results, error}

    请求体：{scripts: ['select_limitup_1d.py', ...], target_date?: 'YYYYMMDD'}
        脚本白名单：select_*.py（条件选股）和 find_*similar*.py（以股选股）。
        响应：{results: [{script, ok, state?, error?}]}"""
    payload = request.get_json(silent=True) or {}
    scripts = payload.get('scripts') or []
    if not isinstance(scripts, list) or not scripts:
        return jsonify({'error': 'scripts 参数不能为空'}), 400
    if len(scripts) > _MAX_SCRIPTS_PER_REQUEST:
        return jsonify({'error': '单次最多启动 %d 个脚本' % _MAX_SCRIPTS_PER_REQUEST}), 400

    # 校验脚本名：必须是 select_*.py 或 find_*similar*.py 且文件存在
    valid_files = ({os.path.basename(p) for p in glob.glob(os.path.join(BASE_DIR, 'select_*.py'))}
                   | {os.path.basename(p) for p in glob.glob(os.path.join(BASE_DIR, 'find_*similar*.py'))})
    target_date = (payload.get('target_date') or '').strip()
    cmd_args = []
    if target_date:
        if not re.fullmatch(r'\d{8}', target_date):
            return jsonify({'error': 'target_date 格式应为 YYYYMMDD'}), 400
        cmd_args.extend(['--target-date', target_date])

    # 脚本级命令行参数（key=脚本名，value=参数字典）：
    #   支持脚本通过 argparse 接收 --xxx 参数，如 find_ma5_shape_similar.py 的 --top
    #   每项 (key, value) 依次拼接为 "--{key} {value}" 追加到该脚本命令行末尾
    scripts_args = payload.get('scripts_args') or {}
    if not isinstance(scripts_args, dict):
        scripts_args = {}
    # 只允许为本次提交的脚本传参，且参数名/数量/长度受限，避免透传任意命令行开关
    script_set = {s.strip() for s in scripts if isinstance(s, str) and s.strip()}
    for key, extra in scripts_args.items():
        if key not in script_set:
            return jsonify({'error': 'scripts_args 含未在 scripts 中的脚本：%s' % key}), 400
        if not isinstance(extra, dict) or len(extra) > _MAX_SCRIPT_ARGS:
            return jsonify({'error': 'scripts_args.%s 格式不合法（最多 %d 个参数）'
                                     % (key, _MAX_SCRIPT_ARGS)}), 400
        for k, v in extra.items():
            if not _SCRIPT_ARG_KEY_RE.fullmatch(str(k)):
                return jsonify({'error': 'scripts_args.%s 的参数名不合法：%s' % (key, k)}), 400
            if v is not None and len(str(v)) > _SCRIPT_ARG_VALUE_MAX:
                return jsonify({'error': 'scripts_args.%s.%s 的值过长（最多 %d 字符）'
                                         % (key, k, _SCRIPT_ARG_VALUE_MAX)}), 400

    results = []
    for raw_script in scripts:
        script = raw_script.strip() if isinstance(raw_script, str) else ''
        if not re.fullmatch(r'[A-Za-z0-9_]+\.py', script):
            results.append({'script': script, 'ok': False, 'error': '脚本名不合法'})
            continue
        if script not in valid_files:
            results.append({'script': script, 'ok': False, 'error': '不是有效的选股策略脚本'})
            continue
        if script in RETIRED_STRATEGY_FILES:
            results.append({'script': script, 'ok': False, 'error': '该策略已下线，无法运行'})
            continue
        script_path = os.path.join(BASE_DIR, script)
        if not os.path.isfile(script_path):
            results.append({'script': script, 'ok': False, 'error': '脚本不存在'})
            continue

        # 组装本脚本的完整命令行：target_date（位置参数）+ 脚本级 --key value 参数
        script_cmd = list(cmd_args)
        extra = scripts_args.get(script)
        if isinstance(extra, dict):
            for k, v in extra.items():
                if v is None or v == '':
                    continue
                script_cmd.extend(['--%s' % k, str(v)])

        # 跨进程文件锁：防止多 Flask 进程/并发请求同时启动同一脚本
        if not _acquire_task_lock(script):
            with _manual_lock:
                current = _manual_state.get(script)
            if current and current.get('status') == 'running':
                results.append({'script': script, 'ok': False,
                                'error': '正在执行中（被并发锁拦截）',
                                'state': {k: v for k, v in current.items() if k != 'proc'}})
            else:
                results.append({'script': script, 'ok': False,
                                'error': '有并发请求正在启动此脚本，请稍后再试'})
            continue

        # 全局并发名额：已满时跳过该脚本，避免一次批量把机器打满
        if not _acquire_child_slot():
            _release_task_lock(script)
            results.append({'script': script, 'ok': False,
                            'error': '系统并发任务已达上限（%d 个），已跳过'
                                     % _MAX_RUNNING_CHILDREN})
            continue

        try:
            with _manual_lock:
                current = _manual_state.get(script)
                if current and current.get('status') == 'running':
                    _release_child_slot()
                    results.append({'script': script, 'ok': False,
                                    'error': '正在执行中，已跳过',
                                    'state': {k: v for k, v in current.items() if k != 'proc'}})
                    continue

                os.makedirs(MANUAL_LOG_DIR, exist_ok=True)
                started = datetime.now()
                run_id = 'strategy_%s_%s' % (started.strftime('%Y%m%d_%H%M%S'),
                                             script[:-3])
                log_name = 'manual_%s_%s.log' % (script[:-3], started.strftime('%Y%m%d_%H%M%S'))
                log_fp = open(os.path.join(MANUAL_LOG_DIR, log_name), 'a', encoding='utf-8')
                try:
                    proc = subprocess.Popen([sys.executable, script_path] + script_cmd,
                                            cwd=BASE_DIR,
                                            stdout=log_fp, stderr=subprocess.STDOUT)
                except OSError as e:
                    log_fp.close()
                    _release_child_slot()
                    results.append({'script': script, 'ok': False, 'error': f'启动失败: {e}'})
                    continue

                state = {'status': 'running', 'start': started.strftime('%Y-%m-%d %H:%M:%S'),
                         'end': None, 'rc': None, 'duration': None,
                         'log': log_name, 'pid': proc.pid, 'run_id': run_id,
                         'biz_date': target_date or None, 'proc': proc}
                _manual_state[script] = state
        except Exception:
            _release_child_slot()
            raise
        finally:
            # Popen 启动 + 内存状态写入完成 → 释放跨进程锁（后续请求靠内存 running 标记拦截）
            _release_task_lock(script)

        threading.Thread(target=_reap_manual_process,
                         args=(script, proc, started, log_fp),
                         kwargs={'source': 'strategy',
                                 'biz_date': target_date or None},
                         daemon=True).start()
        try:
            write_manual_run_log(script, 'running', state['start'], None, None,
                                 log=log_name, source='strategy',
                                 biz_date=target_date or None, run_id=run_id)
        except Exception:
            pass
        results.append({'script': script, 'ok': True,
                        'state': {k: v for k, v in state.items() if k != 'proc'}})

    return jsonify({'results': results}), 202


@app.route('/api/strategies_status')
def api_strategies_status():
    """功能：查询选股策略脚本执行状态（scripts 参数为逗号分隔的脚本名列表）。

    方法：GET
    参数：query/body 参数 scripts
    返回：JSON {statuses}

    响应：{statuses: {select_xxx.py: {status, start, end, rc, duration, log, pid}}}"""
    scripts = request.args.get('scripts', '').strip()
    if not scripts:
        return jsonify({'statuses': {}})
    names = [s.strip() for s in scripts.split(',') if s.strip()]
    with _manual_lock:
        statuses = {n: {k: v for k, v in _manual_state[n].items() if k != 'proc'}
                    for n in names if n in _manual_state}
    return jsonify({'statuses': statuses})


@app.route('/api/cron_log')
def api_cron_log():
    """功能：读取单个任务明细日志（默认末尾 200 行）。

    方法：GET
    参数：query/body 参数 file、src、tail
    返回：JSON {file, content, truncated, error}

    src=cron（默认）读 cron_logs/ 定时编排内的任务日志；
        src=manual 读 manual_logs/ 手动触发产生的日志。"""
    name = request.args.get('file', '')
    src = request.args.get('src', 'cron')
    if not re.match(r'^[\w.\-]+\.log$', name):
        return jsonify({'error': '非法日志文件名'}), 400
    if src not in ('cron', 'manual'):
        return jsonify({'error': '非法日志来源'}), 400
    base_dir = MANUAL_LOG_DIR if src == 'manual' else CRON_LOG_DIR
    if src == 'cron' and name.startswith('daily_stock_'):
        return jsonify({'error': '编排日志不支持明细查看'}), 400
    if src == 'manual' and not name.startswith('manual_'):
        return jsonify({'error': '非法手动日志文件名'}), 400

    path = os.path.join(base_dir, name)
    if not os.path.realpath(path).startswith(os.path.realpath(base_dir) + os.sep) \
            or not os.path.isfile(path):
        return jsonify({'error': '日志文件不存在'}), 404
    try:
        tail_n = max(1, min(int(request.args.get('tail', 200)), 5000))
    except ValueError:
        tail_n = 200
    with open(path, encoding='utf-8', errors='replace') as f:
        lines = f.readlines()
    return jsonify({'file': name, 'content': ''.join(lines[-tail_n:]),
                    'truncated': len(lines) > tail_n})


# 标题形如 "二浪日线选股策略 (select_2wave_daily.py)"，去掉括号内文件名
_TITLE_FILE_SUFFIX = re.compile(r'[（(]\s*(?:select_|find_)[^）)]*\.py\s*[）)]')
# docstring 首行形如 "选股策略: 当日涨停选股策略"，去掉前缀只留策略名
_TITLE_PREFIX = re.compile(r'^选股策略[：:]\s*')
_strategy_meta_cache = {}   # {文件mtime: 元数据}，select/find_similar 文件运行期不变，缓存一次即可


def _parse_strategy_file(path):
    """AST 解析单个 select_*.py，提取策略名/中文名/docstring 选股条件。"""
    filename = os.path.basename(path)
    try:
        with open(path, encoding='utf-8') as f:
            source = f.read()
    except OSError:
        return None
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None

    strategy_name = None
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == 'STRATEGY_NAME':
                    if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                        strategy_name = node.value.value
        # 兜底：部分文件未定义 STRATEGY_NAME 常量，直接把字面量传给入库函数
        if (strategy_name is None and isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == 'record_selected_stocks'
                and node.args and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)):
            strategy_name = node.args[0].value

    doc = ast.get_docstring(tree) or ''
    lines = [ln.rstrip() for ln in doc.splitlines()]
    while lines and not lines[0].strip():
        lines.pop(0)
    # 策略显示名：以脚本中的 STRATEGY_NAME 常量为准（未定义时退回入库函数字面量），
    # 仍没有时才取注释中的「选股策略: xxx」行或 docstring 首行
    title_idx = -1
    title = strategy_name or ''
    if not title:
        for i, ln in enumerate(lines):
            if _TITLE_PREFIX.match(ln.strip()):
                title = _TITLE_PREFIX.sub('', ln.strip()).strip()
                title_idx = i
                break
    if not title and lines:
        title = _TITLE_PREFIX.sub('', _TITLE_FILE_SUFFIX.sub('', lines[0])).strip()
        title_idx = 0
    if not title:
        title = filename
    # 「选股策略」行之外的其余内容作为展开区文案（含选股条件、输出约定等）
    body = '\n'.join(ln for i, ln in enumerate(lines) if i != title_idx).strip()
    return {
        'file': filename,
        'strategy': strategy_name,
        'title': title,
        'doc': body,
    }


# 已下线策略脚本：文件保留（历史数据仍可查），但不在选股策略/相似选股页面展示，也不再允许运行
RETIRED_STRATEGY_FILES = set()


def _load_strategies_meta():
    """扫描全部 select_*.py 和 find_*similar*.py（相似选股），按类别+文件名排序，结果按文件 mtime 缓存。"""
    select_paths = sorted(p for p in glob.glob(os.path.join(BASE_DIR, 'select_*.py'))
                          if os.path.basename(p) not in RETIRED_STRATEGY_FILES)
    find_paths = sorted(p for p in glob.glob(os.path.join(BASE_DIR, 'find_*similar*.py'))
                        if os.path.basename(p) not in RETIRED_STRATEGY_FILES)
    all_paths = select_paths + find_paths
    sig = tuple((p, os.path.getmtime(p)) for p in all_paths)
    if _strategy_meta_cache.get('sig') != sig:
        metas = []
        for p in select_paths:
            m = _parse_strategy_file(p)
            if m:
                m['category'] = '条件选股'
                metas.append(m)
        for p in find_paths:
            m = _parse_strategy_file(p)
            if m:
                m['category'] = '相似选股'
                metas.append(m)
        _strategy_meta_cache.clear()
        _strategy_meta_cache['sig'] = sig
        _strategy_meta_cache['data'] = metas
    return _strategy_meta_cache['data']


def _active_strategy_names():
    """当前仍存在的策略名集合（脚本已删除/已下线的策略不在其中）。"""
    return {m.get('strategy') for m in _load_strategies_meta() if m.get('strategy')}


@app.route('/api/latest_trade_date')
def api_latest_trade_date():
    """功能：返回全市场最近一个交易日（YYYYMMDD）。

    方法：GET
    参数：无
    返回：JSON {latest_date}"""
    from module_query_stock_detail import get_global_latest_trade_date
    d = get_global_latest_trade_date()
    return jsonify({'latest_date': d})


@app.route('/api/recent_trade_dates')
def api_recent_trade_dates():
    """功能：返回最近 N 个交易日（降序，YYYYMMDD），默认 40，上限 250。

    方法：GET
    参数：query/body 参数 days
    返回：JSON {dates}"""
    try:
        days = min(max(int(request.args.get('days', 40)), 1), 250)
    except (TypeError, ValueError):
        days = 40
    rows = query_db(
        "SELECT DISTINCT trade_date FROM stock_daily_t "
        "ORDER BY trade_date DESC LIMIT %s", (days,))
    dates = [str(r['trade_date']) for r in rows] if rows else []
    return jsonify({'dates': dates})


@app.route('/api/strategies')
def api_strategies():
    """功能：返回所有策略名（strategy 逗号串拆分去重）。

    方法：GET
    参数：query/body 参数 category
    返回：JSON {strategies, error}

    category（可选）：'condition'=条件选股（select_*.py），'find_similar'=以股选股（find_*.py），
        指定时只返回该类别脚本对应的策略名，供两类页面的策略下拉框严格隔离。"""
    rows = query_db("SELECT strategy FROM strategy_selected_stock_daily_t")
    if rows is None:
        return jsonify({'error': '数据库连接失败'}), 500
    names = sorted({s.strip() for r in rows
                    for s in (r['strategy'] or '').split(',') if s.strip()})
    category = request.args.get('category', '').strip()
    if category:
        cat_label = '相似选股' if category == 'find_similar' else '条件选股'
        allowed = {m['strategy'] for m in _load_strategies_meta()
                   if m.get('category') == cat_label and m.get('strategy')}
        names = [n for n in names if n in allowed]
    return jsonify({'strategies': names})


@app.route('/api/strategy_analysis')
def api_strategy_analysis():
    """功能：各策略 10 日算术平均涨幅（用于策略结果分析柱状图）。

    方法：GET
    参数：无
    返回：JSON {strategies, error}

    数据来源：strategy_result_analysis_t 表（由 calc_strategy_selected_stock_daily.py 计算写入）。
        返回：JSON {strategies, error}
              按 avg_gain_10d 降序。

    备注：已废弃，前端已改用 /api/strategy_analysis_window（窗口均值）与 /api/strategy_analysis_samples（样本明细）；保留本接口仅作兼容。"""
    rows = query_db(
        "SELECT strategy, avg_gain_10d, stock_count, latest_trade_date "
        "FROM strategy_result_analysis_t ORDER BY avg_gain_10d DESC")
    if rows is None:
        return jsonify({'error': '数据库连接失败'}), 500
    data = [{'strategy': r['strategy'],
             'avg_gain_10d': float(r['avg_gain_10d']) if r['avg_gain_10d'] is not None else None,
             'stock_count': int(r['stock_count']),
             'latest_trade_date': r['latest_trade_date']}
            for r in rows if r['strategy'] in _active_strategy_names()]
    return jsonify({'strategies': data})


@app.route('/api/strategy_analysis_window')
def api_strategy_analysis_window():
    """功能：全部累积选股记录的 N 日算术平均涨跌幅（动态实时计算）。

    方法：GET
    参数：query/body 参数 days、start（开始日期，缺省取最近 30 个交易日前）

    统计样本：strategy_selected_stock_daily_t 中「开始日期至今」的全部选股记录。
    统计窗口：每只股票自命中日起向后滑动 days 个交易日（滑动窗口），不同命中日各自独立取窗口。
    买入价口径：基准价取 T 之后第一个有开盘价的交易日的开盘价（正常即 T+1，
               停牌无开盘价时顺延），与「策略回测」页面口径一致。
          ret = (T+1 起第 N 个交易日收盘 / 买入价 - 1) × 100，不足 N 个未来日时
                按实际已有最后一日收盘计算（至少 1 个未来日才计入）。
          avg_gain：窗口内最高收盘相对买入价的最大涨幅。
          avg_down：窗口内最低收盘相对「策略命中日收盘价」的最大跌幅（即最大回撤口径）。
    直接从 stock_daily_t 实时取价，不依赖 max_gain_10d/max_down_10d 回填。
        样本涨跌幅按窗口天数缓存在 strategy_stat/stat_days<N>.csv：
        每次请求读历史 CSV，只计算新增命中日与窗口未走完（future_days<N）的样本，
        再合并统计，避免每次从头全量重算。
        仅返回当前仍存在的策略（脚本已被删除/下线的策略不出现在柱状图中）。
        返回：JSON {window_dates, price_end_date, strategies, error}
               [{strategy, avg_ret, avg_gain, avg_down, pick_count, sample_count,
                 full_count, partial_count}]}"""
    days = request.args.get('days', default=10, type=int)
    days = max(1, min(days, 60))
    start = (request.args.get('start') or '').strip()
    # selected_date 为 varchar(8) 的 YYYYMMDD，需把日期控件传来的 2026-03-12 归一化，
    # 否则带横线的字符串会按字典序参与比较、导致范围过滤失效
    start = start.replace('-', '').replace('/', '')
    if start and (len(start) != 8 or not start.isdigit()):
        start = ''

    # 1. 统计范围起点：未指定时默认取最近 30 个交易日之前
    if not start:
        d_default = query_db(
            "SELECT DISTINCT trade_date FROM stock_daily_t "
            "ORDER BY trade_date DESC LIMIT 30")
        if d_default is None:
            return jsonify({'error': '数据库连接失败'}), 500
        start = min(r['trade_date'] for r in d_default) if d_default else ''

    # 2. 统计样本：开始日期至今的全部累积选股记录；days 只作为每只股票命中后的持有窗口长度
    if start:
        win_rows = query_db(
            "SELECT DISTINCT selected_date FROM strategy_selected_stock_daily_t "
            "WHERE selected_date>=%s ORDER BY selected_date ASC", (start,))
    else:
        win_rows = query_db(
            "SELECT DISTINCT selected_date FROM strategy_selected_stock_daily_t "
            "ORDER BY selected_date ASC")
    if win_rows is None:
        return jsonify({'error': '数据库连接失败'}), 500
    if not win_rows:
        return jsonify({'window_dates': [], 'strategies': [], 'start': start})
    window_dates = [r['selected_date'] for r in win_rows]
    max_d = window_dates[-1]
    # 开始日期早于表内最早选股日时，实际从最早选股日开始统计
    start = max(start, window_dates[0]) if start else window_dates[0]

    # 3. 最晚命中日之后再取 days 个交易日，保证每只股票命中后 days 个交易日价格可取
    future_rows = query_db(
        "SELECT DISTINCT trade_date FROM stock_daily_t WHERE trade_date>%s "
        "ORDER BY trade_date ASC LIMIT %s", (max_d, days))
    if future_rows is None:
        return jsonify({'error': '数据库连接失败'}), 500
    future_dates = [r['trade_date'] for r in future_rows]
    price_end = future_dates[-1] if future_dates else max_d

    # 4. 取开始日期至最近一个交易日的选股记录
    latest_row = query_db("SELECT MAX(trade_date) d FROM stock_daily_t")
    if latest_row is None:
        return jsonify({'error': '数据库连接失败'}), 500
    latest_d = latest_row[0]['d'] if latest_row and latest_row[0]['d'] else max_d
    picks = query_db(
        "SELECT ts_code, selected_date, strategy FROM strategy_selected_stock_daily_t "
        "WHERE selected_date>=%s AND selected_date<=%s", (start, latest_d))
    if picks is None:
        return jsonify({'error': '数据库连接失败'}), 500

    # 4. 样本涨跌幅：读 strategy_stat 的历史 CSV 缓存，只计算缺失/窗口未走完的样本
    from module_strategy_stat_cache import get_sample_stats
    stats = get_sample_stats(days, picks, price_end, query_db)

    # {strategy: {'pick':总选股数, 'rsum':N日涨跌幅合计, 'gsum':x,'dsum':y,
    #             'n':可计算样本,'full':a,'partial':b}}
    # 最新交易日选入、尚无 T+1 未来行情的股票计入 pick_count 但涨跌幅暂不可算（null）
    sm = {}
    for p in picks:
        m = stats.get((p['ts_code'], p['selected_date']))
        for s in (p.get('strategy') or '').split(','):
            s = s.strip()
            if not s:
                continue
            a = sm.setdefault(s, {'pick': 0, 'rsum': 0.0, 'gsum': 0.0, 'dsum': 0.0, 'n': 0,
                                  'full': 0, 'partial': 0})
            a['pick'] += 1
            if not m:
                continue
            ret, gain, down, fdays = m
            a['rsum'] += ret
            a['gsum'] += gain
            a['dsum'] += down
            a['n'] += 1
            a['full' if fdays >= days else 'partial'] += 1

    # 已删除/已下线策略（脚本已不存在于 _load_strategies_meta）不再参与柱状图展示
    allowed = _active_strategy_names()
    strategies = []
    for name, a in sm.items():
        if allowed and name not in allowed:
            continue
        # 仅统计可计算的样本：最近一个交易日选入、尚无 T+1 行情的记录不参与柱状图
        if not a['n']:
            continue
        strategies.append({
            'strategy': name,
            'avg_ret': round(a['rsum'] / a['n'], 4) if a['n'] else None,
            'avg_gain': round(a['gsum'] / a['n'], 4) if a['n'] else None,
            'avg_down': round(a['dsum'] / a['n'], 4) if a['n'] else None,
            'pick_count': a['pick'],
            'sample_count': a['n'],
            'full_count': a['full'],
            'partial_count': a['partial'],
        })
    strategies.sort(key=lambda x: (x['avg_ret'] is None, -(x['avg_ret'] or 0)))
    return jsonify({'window_dates': window_dates,
                    'start': start,
                    'price_end_date': price_end,
                    'strategies': strategies})


@app.route('/api/strategy_analysis_samples')
def api_strategy_analysis_samples():
    """功能：策略结果分析页下钻：返回某策略的全部累积选股样本，并按 days 参数实时计算最大涨/跌幅。

    方法：GET
    参数：query/body 参数 strategy、start、end、days
    返回：JSON {rows, total, error}

    start/end 为统计样本的日期范围（前端传入全部累积选股记录的起止日）。
    口径与 /api/strategy_analysis_window 完全一致，直接从 stock_daily_t 取价动态计算，
        不依赖 strategy_selected_stock_daily_t 表的 max_gain_10d/max_down_10d 回填字段。
        max_gain_10d：窗口内最高收盘相对 T+1 开盘（买入价）的最大涨幅；
        max_down_10d：窗口内最低收盘相对策略命中日收盘价的最大跌幅（最大回撤）。"""
    strategy = request.args.get('strategy', '').strip()
    # 同 window 接口：selected_date 为 varchar(8)，需归一化日期格式
    start = request.args.get('start', '').strip().replace('-', '').replace('/', '')
    end = request.args.get('end', '').strip().replace('-', '').replace('/', '')
    days = request.args.get('days', default=10, type=int)
    days = max(1, min(days, 60))
    if not strategy or not start or not end:
        return jsonify({'error': '缺少 strategy/start/end 参数'}), 400
    # 已删除/已下线的策略不再提供下钻数据
    if strategy not in _active_strategy_names():
        return jsonify({'rows': [], 'total': 0, 'retired': True})

    rows = query_db(
        "SELECT ts_code, stock_name, selected_date, strategy, selected "
        "FROM strategy_selected_stock_daily_t "
        "WHERE FIND_IN_SET(%s, strategy) AND selected_date>=%s AND selected_date<=%s "
        "ORDER BY selected_date DESC, ts_code", (strategy, start, end))
    if rows is None:
        return jsonify({'error': '数据库连接失败'}), 500

    # 窗口结束日后取最多 days 个交易日，保证 T+days 价格可取（计算周期与统计窗口一致）
    future_rows = query_db(
        "SELECT DISTINCT trade_date FROM stock_daily_t WHERE trade_date>%s "
        "ORDER BY trade_date ASC LIMIT %s", (end, days)) or []
    future_dates = [r['trade_date'] for r in future_rows]
    price_end = future_dates[-1] if future_dates else end

    price_rows = []
    codes = sorted({r['ts_code'] for r in rows})
    for i in range(0, len(codes), 500):
        chunk = codes[i:i + 500]
        cph = ','.join(['%s'] * len(chunk))
        price_rows += query_db(
            f"SELECT ts_code, trade_date, open, close FROM stock_daily_t "
            f"WHERE ts_code IN ({cph}) AND trade_date>=%s AND trade_date<=%s AND close>0",
            chunk + [start, price_end]) or []
    price_map = {}
    open_map = {}
    for r in price_rows:
        price_map.setdefault(r['ts_code'], {})[r['trade_date']] = float(r['close'])
        if r['open'] is not None and float(r['open']) > 0:
            open_map.setdefault(r['ts_code'], {})[r['trade_date']] = float(r['open'])
    sorted_dates = {c: sorted(d) for c, d in price_map.items()}

    for r in rows:
        td = r['selected_date']
        px = price_map.get(r['ts_code'])
        op = open_map.get(r['ts_code'], {})
        base_close = px.get(td) if px else None
        base_open = None
        future_closes = None
        if px and base_close:
            # 买入价：T 之后第一个有开盘价的交易日的开盘价（停牌则顺延）
            buy_date = next((d for d in sorted_dates.get(r['ts_code'], ())
                             if d > td and d in op), None)
            if buy_date is not None:
                base_open = op[buy_date]
                future_closes = [px[d] for d in sorted_dates[r['ts_code']]
                                 if d >= buy_date][:days]
        if future_closes and base_open:
            r['max_gain_10d'] = round((max(future_closes) / base_open - 1) * 100, 2)
            r['max_down_10d'] = round((min(future_closes) / base_close - 1) * 100, 2)
            r['future_days'] = len(future_closes)
        else:
            r['max_gain_10d'] = None
            r['max_down_10d'] = None
            r['future_days'] = 0
    return jsonify({'rows': rows, 'total': len(rows)})


# 模拟账户初始本金（与收益曲线 INITIAL 保持一致）
TRADE_INITIAL_CAPITAL = 1000000.0


def _ensure_account_row(cur, account):
    """若账户在 user_account_t 中无余额记录，则按初始本金自动创建（幂等）。"""
    cur.execute("SELECT 1 FROM user_account_t WHERE account=%s", (account,))
    if not cur.fetchone():
        cur.execute(
            "INSERT INTO user_account_t (account, float_yu_e, available_yu_e) "
            "VALUES (%s, %s, %s)",
            (account, TRADE_INITIAL_CAPITAL, TRADE_INITIAL_CAPITAL))


def _holding_market_value(cur, account):
    """计算当前账号持仓市值：各股票剩余股数 × 最近一个交易日收盘价（股票优先，ETF兜底）。"""
    cur.execute(
        "SELECT ts_code, SUM(CASE WHEN trade_type='买入' THEN volume ELSE -volume END) AS qty "
        "FROM user_stock_trade_t WHERE account=%s GROUP BY ts_code HAVING qty > 0",
        (account,))
    total = 0.0
    for r in cur.fetchall() or []:
        qty = int(r['qty'] or 0)
        if qty <= 0:
            continue
        cur.execute(
            "SELECT close FROM stock_daily_t WHERE ts_code=%s ORDER BY trade_date DESC LIMIT 1",
            (r['ts_code'],))
        px = cur.fetchone()
        if not px:
            cur.execute(
                "SELECT close FROM etf_daily_t WHERE ts_code=%s ORDER BY trade_date DESC LIMIT 1",
                (r['ts_code'],))
            px = cur.fetchone()
        if px and px['close'] is not None:
            total += qty * float(px['close'])
    return round(total, 2)


@app.route('/api/market_pct_median')
def api_market_pct_median():
    """功能：我的股票池「市场统计分析」：统计全市场最近 N 个交易日涨跌幅的中位数。

    方法：GET
    参数：无
    返回：JSON {ok, trade_date, windows:[{days, base_date, median, count}], holdings, error}

    口径：涨跌幅 = 最新交易日收盘价 / N 个交易日前收盘价 - 1（%）；样本为两个交易日
    都有收盘价且大于 0 的个股，取全市场个股涨跌幅的中位数（样本不足 30 只时返回 null）。
    holdings 为当前账号持仓股票在同一批区间上的涨跌幅（pcts 以天数作键）。"""
    account = session.get('account') or ''
    conn = get_mysql_connection()
    if not conn:
        return jsonify({'ok': False, 'error': '数据库连接失败'}), 500
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT DISTINCT trade_date FROM stock_daily_t "
                        "ORDER BY trade_date DESC LIMIT 221")
            dates = [r['trade_date'] for r in cur.fetchall()]
            if not dates:
                return jsonify({'ok': False, 'error': '暂无行情数据'})
            latest = dates[0]
            all_windows = (5, 10, 20, 60, 120, 220)
            # 历史不足 N 个交易日的周期单独标记，页面显示「数据不足」
            windows = [(n, dates[n]) for n in all_windows if n < len(dates)]
            missing = [n for n in all_windows if n >= len(dates)]
            need_dates = [latest] + [d for _, d in windows]
            placeholders = ','.join(['%s'] * len(need_dates))
            cur.execute(f"SELECT trade_date, ts_code, close FROM stock_daily_t "
                        f"WHERE trade_date IN ({placeholders}) AND close > 0",
                        tuple(need_dates))
            closes = {}
            for r in cur.fetchall():
                closes.setdefault(r['trade_date'], {})[r['ts_code']] = float(r['close'])

            # 当前账号持仓（剩余股数 > 0），并补齐股票/ETF 名称与 ETF 收盘价
            holdings = []
            if account:
                cur.execute(
                    "SELECT ts_code, SUM(CASE WHEN trade_type='买入' THEN volume ELSE -volume END) AS qty "
                    "FROM user_stock_trade_t WHERE account=%s GROUP BY ts_code HAVING qty > 0 "
                    "ORDER BY qty DESC", (account,))
                holdings = [(r['ts_code'], int(r['qty'] or 0)) for r in (cur.fetchall() or [])]
            hold_names = {}
            if holdings:
                codes = [c for c, _ in holdings]
                ph = ','.join(['%s'] * len(codes))
                cur.execute(f"SELECT ts_code, stock_name FROM stock_info_t "
                            f"WHERE ts_code IN ({ph})", tuple(codes))
                for r in cur.fetchall() or []:
                    hold_names[r['ts_code']] = r['stock_name']
                rest = [c for c in codes if c not in hold_names]
                if rest:
                    ph2 = ','.join(['%s'] * len(rest))
                    cur.execute(f"SELECT ts_code, csname FROM etf_basic_t "
                                f"WHERE ts_code IN ({ph2})", tuple(rest))
                    for r in cur.fetchall() or []:
                        hold_names[r['ts_code']] = r['csname']
                # 持仓中的 ETF 在 stock_daily_t 无数据，用 etf_daily_t 兜底
                etf_codes = [c for c, _ in holdings
                             if c not in closes.get(latest, {})]
                if etf_codes:
                    ph3 = ','.join(['%s'] * len(etf_codes))
                    cur.execute(f"SELECT trade_date, ts_code, close FROM etf_daily_t "
                                f"WHERE trade_date IN ({placeholders}) "
                                f"AND ts_code IN ({ph3}) AND close > 0",
                                tuple(need_dates) + tuple(etf_codes))
                    for r in cur.fetchall() or []:
                        closes.setdefault(r['trade_date'], {})[r['ts_code']] = float(r['close'])
        base = closes.get(latest, {})
        rows = []
        for n, base_date in windows:
            prev = closes.get(base_date, {})
            pcts = sorted((c / prev[code] - 1) * 100
                          for code, c in base.items()
                          if prev.get(code) and prev[code] > 0)
            m = len(pcts)
            if m < 30:
                rows.append({'days': n, 'base_date': base_date, 'median': None, 'count': m})
                continue
            med = pcts[m // 2] if m % 2 else (pcts[m // 2 - 1] + pcts[m // 2]) / 2
            rows.append({'days': n, 'base_date': base_date,
                         'median': round(med, 2), 'count': m})
        for n in missing:
            rows.append({'days': n, 'base_date': '', 'median': None, 'count': 0,
                         'insufficient': True})
        rows.sort(key=lambda r: r['days'])
        # 持仓股票在各区间的涨跌幅（与全市场同口径）
        hold_rows = []
        for code, qty in holdings:
            pcts = {}
            for n, base_date in windows:
                c1 = closes.get(latest, {}).get(code)
                c0 = closes.get(base_date, {}).get(code)
                pcts[str(n)] = (round((c1 / c0 - 1) * 100, 2)
                                if (c1 and c0 and c0 > 0) else None)
            hold_rows.append({'ts_code': code,
                              'stock_name': hold_names.get(code, code),
                              'qty': qty, 'pcts': pcts})
        return jsonify({'ok': True, 'trade_date': latest, 'windows': rows,
                        'holdings': hold_rows})
    finally:
        close_connection(conn)


@app.route('/api/account_balance')
def api_account_balance():
    """功能：当前登录账号的可用余额/浮动余额（浮动余额 = 可用余额 + 持仓市值）。

    方法：GET
    参数：无
    返回：JSON {account, available_yu_e, float_yu_e, holding_value, error}"""
    account = session.get('account')
    if not account:
        return jsonify({'error': '未登录'}), 401
    conn = get_mysql_connection()
    if not conn:
        return jsonify({'error': '数据库连接失败'}), 500
    try:
        with conn.cursor() as cur:
            _ensure_account_row(cur, account)
            cur.execute(
                "SELECT available_yu_e, float_yu_e FROM user_account_t WHERE account=%s",
                (account,))
            row = cur.fetchone()
            available = float(row['available_yu_e'])
            holding = _holding_market_value(cur, account)
            float_yu_e = round(available + holding, 2)
            cur.execute(
                "UPDATE user_account_t SET float_yu_e=%s WHERE account=%s",
                (float_yu_e, account))
            conn.commit()
        return jsonify({'account': account, 'available_yu_e': round(available, 2),
                        'float_yu_e': float_yu_e, 'holding_value': holding})
    except Exception as e:
        app.logger.warning('account_balance 查询失败: %s', e)
        return jsonify({'error': '查询失败: %s' % e}), 500
    finally:
        close_connection(conn)


@app.route('/api/stock_trade', methods=['GET', 'POST'])
def api_stock_trade():
    """功能：K线买卖记录：查询某只股票某交易日的买卖记录 / 新增一条买卖记录。

    方法：GET / POST
    参数：query/body 参数 code、trade_date、stock_name、name、trade_type、price、volume
    返回：JSON {rows, ok, available_yu_e, float_yu_e, holding_value, error}

    GET  ?code=&trade_date=
        POST {code, name, trade_date, price, volume, trade_type}
             price 必须在当日最低价~最高价范围内，volume 必须为100的正整数倍。
             买入扣减可用余额（不足则拒绝），卖出增加可用余额；随后
             浮动余额 = 可用余额 + 持仓市值（剩余股数 × 最新收盘价）。"""
    if request.method == 'GET':
        code = request.args.get('code', '').strip()
        trade_date = request.args.get('trade_date', '').strip().replace('-', '')
        account = session.get('account') or ''
        if not code:
            return jsonify({'error': '缺少 code 参数'}), 400
        if not account:
            return jsonify({'rows': []})   # 未登录不展示任何买卖标记
        if trade_date:
            rows = query_db(
                "SELECT id, ts_code, stock_name, trade_date, price, volume, trade_type "
                "FROM user_stock_trade_t WHERE account=%s AND ts_code=%s AND trade_date=%s ORDER BY id DESC",
                (account, code, trade_date))
        else:
            # 不传交易日：返回该股票全部买卖记录（用于K线B/S标记）
            rows = query_db(
                "SELECT id, ts_code, stock_name, trade_date, price, volume, trade_type "
                "FROM user_stock_trade_t WHERE account=%s AND ts_code=%s ORDER BY trade_date DESC, id DESC LIMIT 500",
                (account, code))
        if rows is None:
            return jsonify({'error': '数据库连接失败'}), 500
        for r in rows:
            r['price'] = float(r['price'])
            td = r.get('trade_date')
            r['trade_date'] = td.strftime('%Y%m%d') if hasattr(td, 'strftime') else str(td)[:10].replace('-', '')
        return jsonify({'rows': rows})

    data = request.get_json(silent=True) or {}
    code = (data.get('code') or '').strip()
    name = (data.get('stock_name') or data.get('name') or '').strip()
    trade_date = (data.get('trade_date') or '').strip().replace('-', '')
    trade_type = (data.get('trade_type') or '').strip()
    try:
        price = float(data.get('price'))
        volume = int(data.get('volume'))
    except (TypeError, ValueError):
        return jsonify({'error': '价格或数量格式不正确'}), 400
    if not code or not trade_date:
        return jsonify({'error': '缺少股票代码或交易日'}), 400
    if trade_type not in ('买入', '卖出'):
        return jsonify({'error': '交易类型只能是买入或卖出'}), 400
    if volume <= 0 or volume % 100 != 0:
        return jsonify({'error': '数量必须为100股的正整数倍'}), 400
    if not math.isfinite(price) or price <= 0:
        return jsonify({'error': '价格必须为正数'}), 400

    # 校验价格区间：股票优先，ETF 兜底
    day_row = query_db(
        "SELECT high, low FROM stock_daily_t WHERE ts_code=%s AND trade_date=%s",
        (code, trade_date))
    if day_row is None:
        return jsonify({'error': '数据库连接失败'}), 500
    if not day_row:
        day_row = query_db(
            "SELECT high, low FROM etf_daily_t WHERE ts_code=%s AND trade_date=%s",
            (code, trade_date)) or []
    if not day_row:
        return jsonify({'error': '未找到该交易日的行情，无法校验价格'}), 400
    high = float(day_row[0]['high'])
    low = float(day_row[0]['low'])
    if price < low - 1e-6 or price > high + 1e-6:
        return jsonify({'error': '价格需在当日最低价 %.2f ~ 最高价 %.2f 之间' % (low, high)}), 400

    account = session.get('account')
    if not account:
        return jsonify({'error': '未登录'}), 401
    amount = round(price, 3) * volume

    conn = get_mysql_connection()
    if not conn:
        return jsonify({'error': '数据库连接失败'}), 500
    try:
        with conn.cursor() as cur:
            _ensure_account_row(cur, account)
            # 锁定账户余额行，避免并发超买
            cur.execute(
                "SELECT available_yu_e FROM user_account_t WHERE account=%s FOR UPDATE",
                (account,))
            bal = cur.fetchone()
            available = float(bal['available_yu_e'])
            if trade_type == '买入' and available < amount - 1e-6:
                conn.rollback()
                return jsonify({'error': '可用余额不足'}), 400

            # 卖出数量不能超过截至该交易日的持有数量（仅统计当前账号）
            if trade_type == '卖出':
                cur.execute(
                    "SELECT COALESCE(SUM(CASE WHEN trade_type='买入' THEN volume "
                    "ELSE -volume END), 0) AS qty FROM user_stock_trade_t "
                    "WHERE account=%s AND ts_code=%s AND trade_date<=%s", (account, code, trade_date))
                hold = int((cur.fetchone() or {}).get('qty') or 0)
                if hold < volume:
                    conn.rollback()
                    return jsonify({'error': '卖出数量不能大于持有数量（当前持有%d股）'
                                    % max(hold, 0)}), 400

            cur.execute(
                "INSERT INTO user_stock_trade_t "
                "(account, ts_code, stock_name, trade_date, price, volume, trade_type) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (account, code, name, trade_date, round(price, 3), volume, trade_type))

            if trade_type == '买入':
                available -= amount
            else:
                available += amount
            available = round(available, 2)
            # 浮动余额 = 可用余额 + 持仓市值（剩余股数 × 最近收盘价）
            holding = _holding_market_value(cur, account)
            float_yu_e = round(available + holding, 2)
            cur.execute(
                "UPDATE user_account_t SET available_yu_e=%s, float_yu_e=%s WHERE account=%s",
                (available, float_yu_e, account))
            conn.commit()
        return jsonify({'ok': True, 'available_yu_e': available,
                        'float_yu_e': float_yu_e, 'holding_value': holding})
    except Exception as e:
        conn.rollback()
        app.logger.warning('stock_trade 保存失败: %s', e)
        return jsonify({'error': '保存失败: %s' % e}), 500
    finally:
        close_connection(conn)


@app.route('/api/simulated_trades')
def api_simulated_trades():
    """功能：模拟交易：按股票汇总买卖记录并计算至最新收盘的收益率。

    方法：GET
    参数：无
    返回：JSON {rows, total, error}

    收益口径：
          买入总金额 = Σ(买入数量 × 买入价)
          卖出总金额 = Σ(卖出数量 × 卖出价) + 剩余未卖股数 × 最新收盘价
          收益率 = (卖出总金额 - 买入总金额) / 买入总金额 × 100"""
    account = session.get('account')
    if not account:
        return jsonify({'error': '未登录'}), 401
    agg = query_db(
        "SELECT ts_code, MAX(stock_name) AS stock_name, "
        "       SUM(CASE WHEN trade_type='买入' THEN volume ELSE 0 END) AS buy_vol, "
        "       SUM(CASE WHEN trade_type='买入' THEN volume*price ELSE 0 END) AS buy_amt, "
        "       SUM(CASE WHEN trade_type='卖出' THEN volume ELSE 0 END) AS sell_vol, "
        "       SUM(CASE WHEN trade_type='卖出' THEN volume*price ELSE 0 END) AS sell_amt, "
        "       MIN(CASE WHEN trade_type='买入' THEN trade_date END) AS first_buy_date, "
        "       MAX(CASE WHEN trade_type='卖出' THEN trade_date END) AS last_sell_date "
        "FROM user_stock_trade_t WHERE account=%s GROUP BY ts_code",
        (account,))
    if agg is None:
        return jsonify({'error': '数据库连接失败'}), 500

    def _day8(v):
        """统一转成 YYYYMMDD 字符串（兼容 DATE / VARCHAR 存储）。"""
        s = str(v or '').replace('-', '')
        return s if len(s) == 8 else None

    stats = {}
    for r in agg:
        stats[r['ts_code']] = {
            'ts_code': r['ts_code'], 'stock_name': r['stock_name'] or '',
            'buy_volume': int(r['buy_vol'] or 0),
            'buy_amount': float(r['buy_amt'] or 0),
            'sell_volume': int(r['sell_vol'] or 0),
            'sell_amount': float(r['sell_amt'] or 0),
            'first_buy_date': _day8(r['first_buy_date']),
            'last_sell_date': _day8(r['last_sell_date']),
        }

    rows = []
    for code, s in stats.items():
        if s['buy_volume'] <= 0 or s['buy_amount'] <= 0:
            continue   # 仅统计有买入记录的股票
        px = query_db(
            "SELECT trade_date, close FROM stock_daily_t WHERE ts_code=%s "
            "ORDER BY trade_date DESC LIMIT 1", (code,)) or []
        if not px:
            px = query_db(
                "SELECT trade_date, close FROM etf_daily_t WHERE ts_code=%s "
                "ORDER BY trade_date DESC LIMIT 1", (code,)) or []
        latest_close = float(px[0]['close']) if px else None
        latest_date = px[0]['trade_date'] if px else None
        # 未卖出的剩余股数按最新收盘价折算，一并计入卖出总金额
        holding_qty = max(0, s['buy_volume'] - s['sell_volume'])
        holding_value = (holding_qty * latest_close) if latest_close is not None else None
        if holding_value is None:
            sell_amt = None
        else:
            sell_amt = s['sell_amount'] + holding_value
        profit_amt = (sell_amt - s['buy_amount']) if sell_amt is not None else None
        profit_pct = (profit_amt / s['buy_amount'] * 100) if profit_amt is not None else None
        # 持股天数（自然日）：持仓中 → 最近交易日 − 首次买入日；已卖出 → 最后卖出日 − 首次买入日
        latest_date8 = _day8(latest_date)
        hold_days = None
        if s['first_buy_date']:
            try:
                fb = datetime.strptime(s['first_buy_date'], '%Y%m%d').date()
            except ValueError:
                fb = None
            end_s = s['last_sell_date'] if (holding_qty <= 0 and s['last_sell_date']) else latest_date8
            if fb and end_s:
                try:
                    ed = datetime.strptime(end_s, '%Y%m%d').date()
                    if ed >= fb:
                        hold_days = (ed - fb).days
                except ValueError:
                    pass
        rows.append({
            'ts_code': code,
            'stock_name': s['stock_name'],
            'buy_volume': s['buy_volume'],
            'buy_amount': round(s['buy_amount'], 2),
            'sell_volume': s['sell_volume'],
            'sell_amount': round(s['sell_amount'], 2),
            'holding_volume': holding_qty,
            'holding_value': round(holding_value, 2) if holding_value is not None else None,
            'latest_close': latest_close,
            'latest_date': latest_date8,
            'first_buy_date': s['first_buy_date'],
            'last_sell_date': s['last_sell_date'],
            'hold_days': hold_days,
            'profit_amount': round(profit_amt, 2) if profit_amt is not None else None,
            'profit_pct': round(profit_pct, 2) if profit_pct is not None else None,
        })

    rows.sort(key=lambda x: (x['profit_pct'] is None, -(x['profit_pct'] or 0)))
    return jsonify({'rows': rows, 'total': len(rows)})


@app.route('/api/account_profit_curve')
def api_account_profit_curve():
    """功能：账户收益率曲线：逐交易日计算 (账户总资产 - 初始本金) / 初始本金 × 100%。

    方法：GET
    参数：query/body 参数 end、start
    返回：JSON {dates, values, start, end, error}

    账户总资产 = 初始本金 + Σ(卖出金额 - 买入金额) + Σ(持仓股数 × 当日收盘价)
        查询参数：start / end（YYYY-MM-DD，缺省为最近一年）"""
    INITIAL = 1000000.0   # 初始本金
    account = session.get('account')
    if not account:
        return jsonify({'error': '未登录'}), 401

    def norm_day(v):
        s = str(v)[:10]
        if '-' in s:
            return datetime.strptime(s, '%Y-%m-%d').date()
        return datetime.strptime(s, '%Y%m%d').date()

    def parse_day(s):
        try:
            return datetime.strptime((s or '').strip(), '%Y-%m-%d').date()
        except (TypeError, ValueError):
            return None

    latest = query_db("SELECT MAX(trade_date) AS d FROM stock_daily_t")
    if latest is None:
        return jsonify({'error': '数据库连接失败'}), 500
    latest_raw = latest[0]['d'] if latest else None
    if not latest_raw:
        return jsonify({'dates': [], 'values': [], 'start': '', 'end': ''})
    latest_d = norm_day(latest_raw)

    end_d = parse_day(request.args.get('end')) or latest_d
    if end_d > latest_d:
        end_d = latest_d
    start_d = parse_day(request.args.get('start')) or (end_d - timedelta(days=365))
    if start_d > end_d:
        return jsonify({'error': '起始日期不能晚于结束日期'}), 400
    start_s, end_s = start_d.strftime('%Y%m%d'), end_d.strftime('%Y%m%d')

    # 交易日序列：优先取平安银行的日线日期，缺失时退化为全市场去重日期
    rows = query_db(
        "SELECT trade_date FROM stock_daily_t WHERE ts_code=%s "
        "AND trade_date BETWEEN %s AND %s ORDER BY trade_date",
        ('000001.SZ', start_s, end_s))
    if rows is None:
        return jsonify({'error': '数据库连接失败'}), 500
    if not rows:
        rows = query_db(
            "SELECT DISTINCT trade_date FROM stock_daily_t "
            "WHERE trade_date BETWEEN %s AND %s ORDER BY trade_date",
            (start_s, end_s)) or []
    dates_s = [str(r['trade_date']).replace('-', '') for r in rows]

    trades = query_db(
        "SELECT ts_code, trade_date, price, volume, trade_type "
        "FROM user_stock_trade_t WHERE account=%s ORDER BY trade_date, id",
        (account,))
    if trades is None:
        return jsonify({'error': '数据库连接失败'}), 500

    # 每只股票在区间内的收盘价，以及区间开始前最近一个收盘价
    codes = sorted({t['ts_code'] for t in trades})
    price_map, base_price = {}, {}
    for code in codes:
        for table in ('stock_daily_t', 'etf_daily_t'):
            rs = query_db(
                "SELECT trade_date, close FROM %s WHERE ts_code=%%s "
                "AND trade_date BETWEEN %%s AND %%s" % table,
                (code, start_s, end_s))
            if rs is None:
                return jsonify({'error': '数据库连接失败'}), 500
            if rs:
                price_map[code] = {str(r['trade_date']).replace('-', ''): float(r['close'])
                                   for r in rs if r['close'] is not None}
                break
        for table in ('stock_daily_t', 'etf_daily_t'):
            rs = query_db(
                "SELECT close FROM %s WHERE ts_code=%%s AND trade_date < %%s "
                "ORDER BY trade_date DESC LIMIT 1" % table,
                (code, start_s))
            if rs is None:
                return jsonify({'error': '数据库连接失败'}), 500
            if rs:
                base_price[code] = float(rs[0]['close'])
                break

    tn = [(str(t['trade_date']).replace('-', ''), t['ts_code'], t['trade_type'],
           int(t['volume'] or 0), float(t['price'] or 0)) for t in trades]
    cash, qty, last = INITIAL, {}, dict(base_price)
    ti = 0
    out_dates, out_vals = [], []
    for d in dates_s:
        # 先结算截至当日（含）的所有交易
        while ti < len(tn) and tn[ti][0] <= d:
            _, code, typ, vol, px = tn[ti]
            ti += 1
            amt = px * vol
            if typ == '买入':
                cash -= amt
                qty[code] = qty.get(code, 0) + vol
            else:
                cash += amt
                qty[code] = qty.get(code, 0) - vol
        # 更新当日收盘价（停牌沿用最近一次价格）
        for code, m in price_map.items():
            if d in m:
                last[code] = m[d]
        market_value = sum(q * last.get(c, 0.0) for c, q in qty.items() if q > 0)
        equity = cash + market_value
        out_dates.append('%s-%s-%s' % (d[:4], d[4:6], d[6:]))
        out_vals.append(round((equity - INITIAL) / INITIAL * 100, 3))

    return jsonify({'dates': out_dates, 'values': out_vals,
                    'start': '%s-%s-%s' % (start_s[:4], start_s[4:6], start_s[6:]),
                    'end': '%s-%s-%s' % (end_s[:4], end_s[4:6], end_s[6:])})


@app.route('/api/strategies_meta')
def api_strategies_meta():
    """功能：扫描所有 select_*.py，返回策略中文名、入库策略名及选股条件说明。

    方法：GET
    参数：无
    返回：JSON {strategies}"""
    return jsonify({'strategies': _load_strategies_meta()})


@app.route('/api/backtest_strategies')
def api_backtest_strategies():
    """功能：返回已注册的可回测策略列表（来自 backtest_scanner.STRATEGY_REGISTRY）。

    方法：GET
    参数：无
    返回：JSON {strategies}"""
    from backtest_scanner import available_strategies, STRATEGY_REGISTRY
    names = available_strategies()
    strategies = []
    for n in names:
        reg = STRATEGY_REGISTRY[n]
        strategies.append({
            'name': n,
            'module': reg['module'],
            'min_lookback': reg['min_lookback'],
        })
    return jsonify({'strategies': strategies})


@app.route('/api/results')
def api_results():
    """功能：按策略名称 + 日期范围 + 分类查询选股结果。

    方法：GET
    参数：query/body 参数 strategy、start、end、category
    返回：JSON {rows, total, error}

    category（可选）：'condition'=条件选股，'find_similar'=以股选股。
        指定 category 时自动过滤到该分类下的策略名集合。"""
    strategy = request.args.get('strategy', '').strip()
    start = request.args.get('start', '').strip()
    end = request.args.get('end', '').strip()
    category = request.args.get('category', '').strip()

    sql = """
        SELECT ts_code, stock_name, selected_date, strategy, selected, similarity, industry,
               template_stock_name,
               max_gain_10d, max_down_10d, max_gain_20d, max_down_20d,
               sse_index_same_inc, chinext_index_same_inc
        FROM strategy_selected_stock_daily_t
        WHERE 1=1
    """
    params = []
    cat_names = []
    # 按分类过滤策略名
    if category:
        cat_label = '相似选股' if category == 'find_similar' else '条件选股'
        cat_names = [m['strategy'] for m in _load_strategies_meta()
                     if m.get('category') == cat_label and m.get('strategy')]
        if cat_names:
            placeholders = ','.join(['%s'] * len(cat_names))
            # strategy 字段可能含逗号串，用 FIND_IN_SET 逐个 OR
            cond = ' OR '.join([f'FIND_IN_SET(%s, strategy)' for _ in cat_names])
            sql += f" AND ({cond})"
            params.extend(cat_names)
        else:
            sql += " AND 1=0"
    if strategy:
        sql += " AND FIND_IN_SET(%s, strategy)"
        params.append(strategy)
    if start:
        sql += " AND selected_date >= %s"
        params.append(start)
    if end:
        sql += " AND selected_date <= %s"
        params.append(end)
    sql += " ORDER BY selected_date DESC, ts_code"

    rows = query_db(sql, params)
    if rows is None:
        return jsonify({'error': '数据库连接失败'}), 500

    # Decimal → float，便于前端 JSON 序列化
    for r in rows:
        # 同一行可能被多个策略（含两类脚本）选中，按分类只保留本类策略名，
        # 保证条件选股页只显示 select_*.py、以股选股页只显示 find_*.py 的策略
        if cat_names:
            keep = [s.strip() for s in (r.get('strategy') or '').split(',')
                    if s.strip() in cat_names]
            r['strategy'] = ','.join(keep)
        for k in ('max_gain_10d', 'max_down_10d', 'max_gain_20d', 'max_down_20d',
                  'sse_index_same_inc', 'chinext_index_same_inc'):
            if r[k] is not None:
                r[k] = float(r[k])
        # industry 以 JSON 字符串数组存储，接口统一返回列表
        ind = r.get('industry')
        if isinstance(ind, (bytes, bytearray)):
            ind = ind.decode('utf-8', 'replace')
        if isinstance(ind, str):
            try:
                r['industry'] = json.loads(ind)
            except (ValueError, TypeError):
                r['industry'] = [ind] if ind else None
    return jsonify({'rows': rows, 'total': len(rows)})


@app.route('/api/results_latest_date')
def api_results_latest_date():
    """功能：返回指定分类/策略下有数据的最近一个交易日（YYYYMMDD）。

    方法：GET
    参数：query/body 参数 category、strategy
    返回：JSON {latest_date, error}

    category（可选）：'condition' | 'find_similar'"""
    category = request.args.get('category', '').strip()
    strategy = request.args.get('strategy', '').strip()

    sql = "SELECT MAX(selected_date) AS d FROM strategy_selected_stock_daily_t WHERE 1=1"
    params = []
    if category:
        cat_label = '相似选股' if category == 'find_similar' else '条件选股'
        cat_names = [m['strategy'] for m in _load_strategies_meta()
                     if m.get('category') == cat_label and m.get('strategy')]
        if cat_names:
            cond = ' OR '.join([f'FIND_IN_SET(%s, strategy)' for _ in cat_names])
            sql += f" AND ({cond})"
            params.extend(cat_names)
        else:
            sql += " AND 1=0"
    if strategy:
        sql += " AND FIND_IN_SET(%s, strategy)"
        params.append(strategy)

    rows = query_db(sql, params)
    if rows is None:
        return jsonify({'error': '数据库连接失败'}), 500
    return jsonify({'latest_date': (rows[0] or {}).get('d') if rows else None})


# ---------------------------------------------------------------------------
# 策略回测：异步任务（后台 daemon 线程执行，切换页面不中断；完成后结果落库可直接查询）
# ---------------------------------------------------------------------------
# {task_id: {status, strategy, start_date, end_date, stage, progress,
#            start, end, duration, result, error, ...}}
_backtest_tasks = {}
_backtest_tasks_lock = threading.Lock()
_BACKTEST_TASKS_MAX = 20   # 内存中最多保留最近 20 个任务，超出清理最早的已结束任务
# 同时执行的回测任务上限：最多 3 个策略并行，超出的任务排队等待空闲配额
_BACKTEST_MAX_CONCURRENCY = 3
# 回测子进程：日志目录与停止标记目录（停止标记放在临时目录，避免污染项目目录）
BACKTEST_WORKER_LOG_DIR = os.path.join(BASE_DIR, 'backtest_logs')
BACKTEST_STOP_DIR = os.path.join(tempfile.gettempdir(), 'myfirstqt_bt_stop')
_backtest_slots = threading.BoundedSemaphore(_BACKTEST_MAX_CONCURRENCY)
# task_id → threading.Event，用于通知守护线程中止扫描
_backtest_stop_events = {}


def _backtest_queue_position_locked(task_id):
    """排队位次（调用方需持有 _backtest_tasks_lock）。

    返回值 = 创建时间早于当前任务的在途任务数 + 1，1 表示排在最前面。
    任务不在内存中时返回 0。
    """
    t = _backtest_tasks.get(task_id)
    if not t:
        return 0
    key = (t.get('start') or '', task_id)
    earlier = sum(1 for k, v in _backtest_tasks.items()
                  if v.get('status') == 'running'
                  and (v.get('start') or '', k) < key)
    return earlier + 1


def _backtest_concurrency_locked():
    """并发配额使用情况（调用方需持有 _backtest_tasks_lock）。"""
    running = queued = 0
    for v in _backtest_tasks.values():
        if v.get('status') != 'running':
            continue
        if v.get('stage') == 'queued':
            queued += 1
        else:
            running += 1
    return {'max': _BACKTEST_MAX_CONCURRENCY, 'running': running, 'queued': queued}


def _acquire_backtest_slot(task_id, stop_event):
    """等待并发配额（最多 _BACKTEST_MAX_CONCURRENCY 个任务并行）。

    排队期间把任务 stage 置为 queued 并刷新 queue_position，前端据此显示排队提示。
    返回 True 表示已获得配额；返回 False 表示等待期间任务被停止。
    """
    while True:
        if _backtest_slots.acquire(timeout=0.5):
            with _backtest_tasks_lock:
                t = _backtest_tasks.get(task_id)
                if t:
                    t['stage'] = 'scanning'
                    t['queue_position'] = 0
            return True
        if stop_event and stop_event.is_set():
            return False
        with _backtest_tasks_lock:
            t = _backtest_tasks.get(task_id)
            if t:
                t['stage'] = 'queued'
                t['queue_position'] = _backtest_queue_position_locked(task_id)


def _run_backtest_task(task_id, account, task_name, strategy,
                       start_date, end_date, strategy_file):
    """后台线程：等待并发配额 → 启动独立子进程执行扫描与回测 → 回收任务状态。

    扫描是纯 CPU 计算的 Python 循环，跑在 Flask 进程内会与 Web 请求抢 GIL
    （实测同一接口空闲 0.14s，回测扫描时被拖到 20s 以上），因此交给
    subprocess 调用 backtest_worker.py；进度由子进程直接写 backtest_task_t。
    子进程退出后本线程把内存任务移除，状态与结果统一从数据库读取。
    """
    from backtest_backend import (finish_backtest_task, get_backtest_task,
                                  set_backtest_task_stage)

    stop_event = _backtest_stop_events.get(task_id)
    slot_acquired = False
    log_fp = None
    proc = None
    stop_file = os.path.join(BACKTEST_STOP_DIR, task_id + '.stop')
    try:
        # 0. 并发配额：最多 3 个任务同时执行，其余排队等待
        if not _acquire_backtest_slot(task_id, stop_event):
            raise _TaskStopped()
        slot_acquired = True

        os.makedirs(BACKTEST_STOP_DIR, exist_ok=True)
        os.makedirs(BACKTEST_WORKER_LOG_DIR, exist_ok=True)
        try:
            if os.path.exists(stop_file):
                os.remove(stop_file)
        except OSError:
            pass

        # 1~3 步（扫描 / 计算 / 落库）全部在子进程内完成
        cmd = [sys.executable, os.path.join(BASE_DIR, 'backtest_worker.py'),
               '--task-id', task_id,
               '--strategy', strategy,
               '--start', start_date,
               '--end', end_date,
               '--parent-pid', str(os.getpid()),
               '--stop-file', stop_file]
        if strategy_file:
            cmd += ['--strategy-file', strategy_file]
        log_path = os.path.join(BACKTEST_WORKER_LOG_DIR, task_id + '.log')
        log_fp = open(log_path, 'a', encoding='utf-8')
        proc = subprocess.Popen(cmd, cwd=BASE_DIR, stdin=subprocess.DEVNULL,
                                stdout=log_fp, stderr=subprocess.STDOUT)
        with _backtest_tasks_lock:
            t = _backtest_tasks.get(task_id)
            if t:
                t.update(stage='scanning', pid=proc.pid, log=log_path)
        set_backtest_task_stage(task_id, 'scanning')

        rc = proc.wait()
        # 子进程未写入终态（被 kill / 崩溃）时补失败状态，避免前端一直轮询
        row = get_backtest_task(task_id) or {}
        if row.get('status') == 'running':
            finish_backtest_task(task_id, 'failed',
                                 error='回测进程异常退出（退出码 %s），详见日志 %s'
                                       % (rc, log_path))
    except _TaskStopped:
        finish_backtest_task(task_id, 'stopped', error='任务已停止')
    except Exception as e:
        finish_backtest_task(task_id, 'failed', error=str(e))
    finally:
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()   # 兜底：线程异常退出时不留孤儿进程
            except OSError:
                pass
        try:
            if os.path.exists(stop_file):
                os.remove(stop_file)
        except OSError:
            pass
        if log_fp:
            log_fp.close()
        if slot_acquired:
            _backtest_slots.release()
        _backtest_stop_events.pop(task_id, None)
        # 子进程已结束：移除内存任务，后续状态/结果统一从数据库读
        with _backtest_tasks_lock:
            _backtest_tasks.pop(task_id, None)


class _TaskStopped(Exception):
    """内部信号：任务被用户停止。"""
    pass


def _backtest_task_public(t, include_result=False):
    """任务状态对外视图（去掉内部字段，明细结果按需携带）。"""
    if not t:
        return None
    view = {k: v for k, v in t.items() if k not in ('result', 'pid', 'log')}
    if include_result and t.get('result'):
        view['result'] = t['result']
    return view


@app.route('/api/backtest_analysis', methods=['POST'])
def api_backtest_analysis():
    """功能：策略回测分析（异步）：按指定策略 + 日期范围扫描 stock_daily_t 找出符合条件的股票， 后台计算回测指标并持久化到 strategy_backtest_result_t。

    方法：POST
    参数：query/body 参数 strategy、start_date、end_date、task_name
    返回：JSON {ok, task_id, error, message}

    立即返回 202 + task_id，前端通过 GET /api/backtest_task_status?task_id= 轮询。
        相同策略+日期范围的任务正在执行时直接复用，不重复启动。"""
    data = request.get_json(silent=True) or {}
    strategy = (data.get('strategy') or '').strip() or None
    start_date = (data.get('start_date') or '').strip() or None
    end_date = (data.get('end_date') or '').strip() or None
    task_name = (data.get('task_name') or '').strip() or None

    if not strategy or not start_date or not end_date:
        return jsonify({'error': '请指定策略、起始日期和结束日期'}), 400
    if not task_name:
        return jsonify({'error': '请填写回测任务名称'}), 400

    # 任务归属当前登录账号，名称格式：账号-策略名_起始~结束
    account = session.get('account') or ''

    # 按策略名查找对应的策略 .py 文件
    strategy_file = None
    for m in _load_strategies_meta():
        if m.get('strategy') == strategy:
            strategy_file = m.get('file')
            break

    import uuid
    with _backtest_tasks_lock:
        # 相同参数的在途任务直接复用（防止重复扫描）
        for tid, t in _backtest_tasks.items():
            if (t.get('status') == 'running' and t.get('strategy') == strategy
                    and t.get('start_date') == start_date
                    and t.get('end_date') == end_date
                    and t.get('account') == account):
                return jsonify({'ok': True, 'task_id': tid,
                                'message': '相同参数的回测任务正在执行中'}), 202

        task_id = 'bt_' + datetime.now().strftime('%Y%m%d%H%M%S') + '_' + uuid.uuid4().hex[:8]
        started = datetime.now()
        _backtest_tasks[task_id] = {
            'task_id': task_id,
            'account': account,
            'task_name': task_name,
            'status': 'running',
            'stage': 'queued',
            'strategy': strategy,
            'start_date': start_date,
            'end_date': end_date,
            'strategy_file': strategy_file,
            'progress': None,
            'queue_position': None,
            'start': started.strftime('%Y-%m-%d %H:%M:%S'),
            'end': None,
            'duration': None,
            'result': None,
            'error': None,
        }
        _backtest_stop_events[task_id] = threading.Event()
        # 清理超出上限的最早已结束任务（done/failed/stopped）
        finished = [(tid, t) for tid, t in _backtest_tasks.items()
                    if t.get('status') in ('done', 'failed', 'stopped')]
        finished.sort(key=lambda x: x[1].get('end') or '')
        if len(finished) >= _BACKTEST_TASKS_MAX:
            for tid, _ in finished[:-_BACKTEST_TASKS_MAX + 1]:
                _backtest_tasks.pop(tid, None)
                _backtest_stop_events.pop(tid, None)

        # 并发配额已满时新任务进入排队，返回排队位次供前端提示
        in_flight = sum(1 for x in _backtest_tasks.values()
                        if x.get('status') == 'running')
        queued = in_flight > _BACKTEST_MAX_CONCURRENCY
        ahead = max(0, in_flight - _BACKTEST_MAX_CONCURRENCY)

    # 任务注册落库（失败不阻断内存中的执行，仅记录提示）
    from backtest_backend import create_backtest_task
    create_backtest_task(task_id, account, task_name, strategy,
                       strategy_file, start_date, end_date)

    threading.Thread(target=_run_backtest_task,
                     args=(task_id, account, task_name, strategy,
                           start_date, end_date, strategy_file),
                     daemon=True).start()
    resp = {'ok': True, 'task_id': task_id,
            'max_concurrency': _BACKTEST_MAX_CONCURRENCY}
    if queued:
        resp['queued'] = True
        resp['ahead'] = ahead
        resp['message'] = (f'已有 {_BACKTEST_MAX_CONCURRENCY} 个回测任务在并行执行，'
                           f'本任务排队等待（前面还有 {ahead} 个）')
    return jsonify(resp), 202


@app.route('/api/backtest_task_status')
def api_backtest_task_status():
    """功能：查询单个回测异步任务状态（含完成后的完整回测结果）。

    方法：GET
    参数：query/body 参数 task_id
    返回：JSON {error}；JSON（结构见实现说明）

    优先读进程内任务（刚完成的内存任务携带完整结果）；
        进程内没有（如服务重启后）则读 backtest_task_t 注册表，
        已完成任务从 strategy_backtest_result_t 还原完整结果。"""
    task_id = (request.args.get('task_id') or '').strip()
    if not task_id:
        return jsonify({'error': '缺少 task_id'}), 400
    with _backtest_tasks_lock:
        t = _backtest_tasks.get(task_id)
        if t:
            view = _backtest_task_public(t, include_result=True)
            view['concurrency'] = _backtest_concurrency_locked()
            sub_pid = t.get('pid')
        else:
            view = None
            sub_pid = None

    # 子进程执行中：进度/阶段以数据库为准（子进程直接写 backtest_task_t）
    if view is not None and sub_pid:
        from backtest_backend import get_backtest_task
        row = get_backtest_task(task_id)
        if row:
            view['status'] = row.get('status') or view.get('status')
            view['stage'] = row.get('stage') or view.get('stage')
            view['queue_position'] = 0
            if row.get('progress'):
                view['progress'] = row['progress']
            if row.get('error'):
                view['error'] = row['error']
        return jsonify(view)
    if view is not None:
        return jsonify(view)

    # 进程内无任务 → 查数据库注册表
    from backtest_backend import get_backtest_task, load_saved_backtest_result
    task = get_backtest_task(task_id)
    if not task:
        return jsonify({'error': '任务不存在'}), 404

    if task['status'] == 'done':
        if task.get('saved'):
            result = load_saved_backtest_result(
                task['strategy'], task['start_date'], task['end_date'])
            if isinstance(result, dict) and not result.get('error'):
                task['result'] = result
        if 'result' not in task:
            # 完成但区间内无选股（无结果明细），给出空结果占位
            task['result'] = {
                'strategy': task['strategy'],
                'start_date': task['start_date'],
                'end_date': task['end_date'],
                'strategy_file': task.get('strategy_file'),
                'total_stocks': 0,
                'message': '回测区间未选出符合条件的股票，无明细数据',
                'saved': task.get('saved', False),
            }
    return jsonify(task)


@app.route('/api/backtest_task_stop', methods=['POST'])
def api_backtest_task_stop():
    """功能：停止运行中的回测任务（仅任务所属账号可停止）。

    方法：POST
    参数：query/body 参数 task_id
    返回：JSON {ok, status, error, message}

    守护线程在扫描交易日间隙收到停止信号后退出，任务标记为 stopped；
        若服务已重启（线程不存在），直接将数据库中运行中任务标记为 stopped。"""
    data = request.get_json(silent=True) or {}
    task_id = (data.get('task_id') or '').strip()
    if not task_id:
        return jsonify({'error': '缺少 task_id'}), 400

    account = session.get('account') or ''
    with _backtest_tasks_lock:
        t = _backtest_tasks.get(task_id)
        if t:
            if t.get('account') != account:
                return jsonify({'error': '无权停止他人任务'}), 403
            if t.get('status') != 'running':
                return jsonify({'ok': False, 'message': '任务不在运行中'}), 200
            ev = _backtest_stop_events.get(task_id)
            if ev:
                ev.set()
            t['stage'] = 'stopping'
            # 子进程执行中：写停止标记文件，子进程在交易日间隙检查后自行退出
            try:
                os.makedirs(BACKTEST_STOP_DIR, exist_ok=True)
                with open(os.path.join(BACKTEST_STOP_DIR, task_id + '.stop'), 'w'):
                    pass
            except OSError:
                pass
            from backtest_backend import set_backtest_task_stage
            set_backtest_task_stage(task_id, 'stopping')
            return jsonify({'ok': True, 'status': 'stopping'})

    # 进程内无任务（服务重启过）→ 校验账号归属后直接标记数据库
    from backtest_backend import get_backtest_task, mark_backtest_task_stopped
    task = get_backtest_task(task_id)
    if not task:
        return jsonify({'error': '任务不存在'}), 404
    if task.get('account') != account:
        return jsonify({'error': '无权停止他人任务'}), 403
    if task.get('status') != 'running':
        return jsonify({'ok': False, 'message': '任务不在运行中'}), 200
    affected = mark_backtest_task_stopped(task_id)
    return jsonify({'ok': bool(affected), 'status': 'stopped'})


@app.route('/api/backtest_task_delete', methods=['POST'])
def api_backtest_task_delete():
    """功能：删除一条回测任务记录（连同其保存的回测明细）。

    方法：POST
    参数：body 参数 task_id
    返回：JSON {ok, deleted_results}；JSON {error}

    运行中的任务需先停止；无其它任务共用同一「策略+区间」时才删除明细结果。"""
    data = request.get_json(silent=True) or {}
    task_id = (data.get('task_id') or '').strip()
    if not task_id:
        return jsonify({'error': '缺少 task_id'}), 400

    from backtest_backend import get_backtest_task, delete_backtest_task
    task = get_backtest_task(task_id)
    if not task:
        return jsonify({'error': '任务不存在'}), 404
    account = session.get('account') or ''
    if task.get('account') != account:
        return jsonify({'error': '无权删除他人任务'}), 403

    with _backtest_tasks_lock:
        running = _backtest_tasks.get(task_id) or {}
        if running.get('status') == 'running':
            return jsonify({'error': '任务正在运行，请先停止后再删除'}), 409
        res = delete_backtest_task(task_id)
        if res.get('ok'):
            _backtest_tasks.pop(task_id, None)
            _backtest_stop_events.pop(task_id, None)

    if not res.get('ok'):
        err = res.get('error') or '删除失败'
        return jsonify({'error': err}), (409 if '正在运行' in err else 500)
    return jsonify({'ok': True, 'deleted_results': res.get('deleted_results', 0)})


@app.route('/api/backtest_tasks_recent')
def api_backtest_tasks_recent():
    """功能：返回回测任务列表（读 backtest_task_t 注册表，重启不丢失）。

    方法：GET
    参数：query/body 参数 account、strategy、start_date、end_date
    返回：JSON（结构见实现说明）

    查询参数：
          account     ：账号筛选，缺省为当前登录账号
          strategy/start_date/end_date：策略与日期范围筛选"""
    from backtest_backend import list_backtest_tasks
    account = (request.args.get('account') or '').strip() \
        or session.get('account') or ''
    result = list_backtest_tasks(
        account=account,
        strategy=(request.args.get('strategy') or '').strip() or None,
        start_date=(request.args.get('start_date') or '').strip() or None,
        end_date=(request.args.get('end_date') or '').strip() or None,
    )
    if 'error' in result:
        return jsonify(result), 500
    return jsonify(result)


@app.route('/api/backtest_accounts')
def api_backtest_accounts():
    """功能：返回提交过回测任务的账号去重列表，供任务列表账号筛选下拉。

    方法：GET
    参数：无
    返回：JSON（结构见实现说明）"""
    from backtest_backend import list_backtest_accounts
    result = list_backtest_accounts()
    if 'error' in result:
        return jsonify(result), 500
    result['current'] = session.get('account') or ''
    return jsonify(result)


def _fmt_date(d):
    """YYYYMMDD → YYYY-MM-DD（供前端 x 轴与 markLine 对齐使用）。"""
    return f"{d[:4]}-{d[4:6]}-{d[6:8]}" if d and len(d) == 8 else d


@app.route('/api/wave_pattern')
def api_wave_pattern():
    """功能：浪形点位：按策略返回该股票在指定交易日前的浪形折线点。

    方法：GET
    参数：query/body 参数 code、strategy、end
    返回：JSON {points, error}；JSON（结构见实现说明）

    参数：query/body 参数 code、strategy、end
              end 浪形识别截止交易日（YYYYMMDD，可空则取最新交易日）。
        返回：JSON {points, error}；JSON（结构见实现说明）
        仅「2浪日线选股」有浪形点位，其余策略返回空数组。"""
    code = request.args.get('code', '').strip()
    if not code:
        return jsonify({'points': [], 'error': '缺少 code 参数'}), 400
    try:
        from module_wave_pattern import get_wave_points
        data = get_wave_points(code, request.args.get('strategy', ''),
                               request.args.get('end', ''))
    except Exception as exc:
        return jsonify({'points': [], 'error': str(exc)}), 500
    return jsonify(data)


@app.route('/api/kline')
def api_kline():
    """功能：返回个股最近 KLINE_DAYS 个交易日前复权日K及策略选中标记。

    方法：GET
    参数：query/body 参数 code
    返回：JSON {ts_code, stock_name, klines, vols, amounts, basic, industry, industries, holder_tags, marks, error}"""
    code = request.args.get('code', '').strip()
    if not code:
        return jsonify({'error': '缺少 code 参数'}), 400

    # 本接口要连查 7 次数据库，每次 query_db 都新建/关闭连接（单次约 16ms），
    # 这里统一复用同一个连接，省掉约 0.1 秒的建连开销
    conn = get_mysql_connection()
    if not conn:
        return jsonify({'error': '数据库连接失败'}), 500

    def q(sql, params=()):
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall()

    try:
        # 最近 200 个交易日（子查询取日期后正序返回）；关联每日流通市值用于悬浮卡片的换手率
        rows = q("""
            SELECT t.trade_date, t.open, t.high, t.low, t.close, t.pre_close,
                   t.pct_chg, t.vol, t.amount, b.circ_mv
            FROM (
                SELECT trade_date, open, high, low, close, pre_close, pct_chg, vol, amount
                FROM stock_daily_t
                WHERE ts_code = %s
                ORDER BY trade_date DESC
                LIMIT %s
            ) t
            LEFT JOIN stock_daily_basic_info_t b
                   ON b.ts_code = %s AND b.trade_date = t.trade_date
            ORDER BY t.trade_date
        """, (code, KLINE_DAYS, code))
        if not rows:
            return jsonify({'error': f'未找到 {code} 的行情数据'}), 404

        earliest = rows[0]['trade_date']

        # 该区间内的策略选中记录（含股票名称）
        marks = q("""
            SELECT selected_date, strategy, stock_name
            FROM strategy_selected_stock_daily_t
            WHERE ts_code = %s AND selected_date >= %s
            ORDER BY selected_date
        """, (code, earliest)) or []

        stock_name = next((m['stock_name'] for m in marks if m.get('stock_name')), None)
        if not stock_name:
            name_rows = q("SELECT stock_name FROM stock_info_t WHERE ts_code = %s", (code,))
            stock_name = name_rows[0]['stock_name'] if name_rows else None
        # 最新总市值/TTM PE（stock_daily_basic_info_t，总市值单位为万元）
        basic_rows = q("""
            SELECT trade_date, total_mv, circ_mv, pe_ttm
            FROM stock_daily_basic_info_t
            WHERE ts_code = %s AND trade_date <= %s
            ORDER BY trade_date DESC
            LIMIT 1
        """, (code, rows[-1]['trade_date']))
        basic = None
        if basic_rows:
            b = basic_rows[0]
            basic = {
                'trade_date': _fmt_date(b['trade_date']),
                'total_mv_yi': round(b['total_mv'] / 10000, 2) if b['total_mv'] is not None else None,
                'circ_mv_yi': round(b['circ_mv'] / 10000, 2) if b['circ_mv'] is not None else None,
                'pe_ttm': b['pe_ttm'],
            }
        # 最新股东人数（K线左上角指标行，紧跟总市值展示）
        hn_rows = q("SELECT holder_num FROM stock_sharehold_num_t "
                    "WHERE ts_code = %s AND holder_num IS NOT NULL "
                    "ORDER BY end_date DESC LIMIT 1", (code,))
        holder_num = int(hn_rows[0]['holder_num']) if hn_rows else None
        if basic is None and holder_num is not None:
            basic = {}
        if basic is not None:
            basic['holder_num'] = holder_num
        # 近一年涨跌幅（K线指标栏）：最近收盘价 相对 220 个交易日前的收盘价
        # 按交易日口径取第 221 条记录（不足 221 条时取最早一条），不按自然日推算
        LAST_TRADING_DAYS = 220
        year_pct = None
        last_date = rows[-1]['trade_date']
        hist_rows = q("SELECT trade_date, close FROM stock_daily_t "
                      "WHERE ts_code = %s AND close IS NOT NULL AND trade_date <= %s "
                      "ORDER BY trade_date DESC LIMIT %s",
                      (code, last_date, LAST_TRADING_DAYS + 1)) or []
        last_close = rows[-1]['close']
        if len(hist_rows) > 1 and hist_rows[-1]['close'] and last_close:
            base_close = float(hist_rows[-1]['close'])
            if base_close > 0:
                year_pct = round((float(last_close) - base_close) / base_close * 100, 2)
        if basic is None and year_pct is not None:
            basic = {}
        if basic is not None:
            basic['year_pct'] = year_pct
        # 所属行业/板块（东方财富行业板块，供K线标题悬浮卡片展示）
        # 一只股票通常归属多个板块，取前 10 个（至少 5 个，数据不足时返回实际数量）
        ind_rows = q("SELECT board_name FROM stock_dfcf_industry_t WHERE ts_code = %s "
                     "ORDER BY id LIMIT 20", (code,))
        # 展示层去掉申万层级后缀（Ⅱ/Ⅲ），同前缀只保留一次（不区分二级/三级）
        industries = []
        for r in ind_rows or []:
            nm = re.sub(r'[ⅡⅢ]$', '', (r.get('board_name') or '').strip())
            if nm and nm not in industries:
                industries.append(nm)
            if len(industries) >= 10:
                break
        industry = industries[0] if industries else None
        # 公募基金持仓占流通股本合计超过 25% 视为基金重仓：补一个【基金重仓】标签（红色由前端统一样式标注）
        # 行业板块列表里若已有“基金重仓”则不重复追加
        if '基金重仓' not in industries and code in _fund_heavy_codes():
            if len(industries) >= 10:
                industries.pop()   # 前端只展示前 10 个，避免新增标签挤掉真实行业
            industries.insert(0, '基金重仓')
        # 十大股东/十大流通股东中是否有社保基金持股（用于 K 线行业标签栏）
        holder_tags = []
        try:
            holder_rows = q("""
                SELECT 1 AS n FROM stock_top10_sharehold_t
                WHERE ts_code = %s
                  AND end_date = (SELECT MAX(end_date) FROM stock_top10_sharehold_t WHERE ts_code = %s)
                  AND (holder_type LIKE '%%社保%%' OR holder_name LIKE '%%社保%%')
                LIMIT 1
            """, (code, code))
            if holder_rows:
                holder_tags.append('社保持股')
        except Exception:
            holder_tags = []
    finally:
        close_connection(conn)
    klines, vols, amounts = [], [], []
    for r in rows:
        klines.append({
            'date': _fmt_date(r['trade_date']),
            # ECharts 蜡烛图约定：[open, close, low, high]
            'ohlc': [r['open'], r['close'], r['low'], r['high']],
            'pct_chg': r['pct_chg'],
            'circ_mv': r['circ_mv'],   # 当日流通市值（万元），用于换手率
        })
        vols.append(r['vol'])
        amounts.append(r['amount'])   # 千元（stock_daily_t.amount 单位为千元）
    return jsonify({
        'ts_code': code,
        'stock_name': stock_name,
        'klines': klines,
        'vols': vols,
        'amounts': amounts,
        'basic': basic,
        'industry': industry,
        'industries': industries,
        'holder_tags': holder_tags,
        'marks': [{'date': _fmt_date(m['selected_date']),
                   'strategy': m['strategy']} for m in marks],
    })


# ---- K线浮层压力位/支撑位的手工调整值（按股票最新 trade_date 行存储） ----
_SR_CODE_RE = re.compile(r'^\d{6}(\.(SH|SZ|BJ|CSI))?$', re.IGNORECASE)


def _normalize_sr_code(code):
    """校验代码：6 位数字，可选 .SH/.SZ/.BJ/.CSI 后缀；非法返回 None。"""
    code = (code or '').strip().upper()
    return code if _SR_CODE_RE.match(code) else None


def _resolve_sr_ts_code(code):
    """把 6 位代码补全为行情表中的 ts_code。

    优先在 stock_daily_t（个股）中查找，未命中时回退到 index_daily_t（指数），
    这样大盘指标概览页的指数 K 线也能把压力/支撑线保存到 stock_line_t。
    """
    for table in ('stock_daily_t', 'index_daily_t'):
        rows = query_db(
            "SELECT DISTINCT ts_code FROM %s "
            "WHERE ts_code = %%s OR ts_code LIKE %%s LIMIT 3" % table,
            (code, code + '.%'),
        )
        if not rows:
            continue
        for r in rows:
            if r['ts_code'] == code:
                return code
        return rows[0]['ts_code']
    return None


def _resolve_etf_ts_code(code):
    """把 ETF 代码补全为 etf_basic_t 实际使用的 ts_code（如 588000.SH）。"""
    rows = query_db(
        "SELECT ts_code FROM etf_basic_t "
        "WHERE ts_code = %s OR ts_code LIKE %s LIMIT 1",
        (code, code + '.%'),
    )
    return rows[0]['ts_code'] if rows else None


def _parse_sr_levels(value):
    """TEXT(JSON 数组) → float 列表；NULL/空/非法值返回空数组。"""
    if not value:
        return []
    try:
        arr = json.loads(value)
    except (TypeError, ValueError):
        return []
    if not isinstance(arr, list):
        return []
    out = []
    for x in arr[:10]:
        try:
            f = float(x)
        except (TypeError, ValueError):
            continue
        if math.isfinite(f):
            out.append(f)
    return out


def _parse_trend_lines(value):
    """TEXT(JSON 数组) → 趋势线列表 [{s:[日期,价格], e:[日期,价格]}]；非法值返回空数组。"""
    if not value:
        return []
    try:
        arr = json.loads(value)
    except (TypeError, ValueError):
        return []
    if not isinstance(arr, list):
        return []
    out = []
    for item in arr[:10]:
        if not isinstance(item, dict):
            continue
        s, e = item.get('s'), item.get('e')
        if not (isinstance(s, list) and isinstance(e, list) and len(s) == 2 and len(e) == 2):
            continue
        try:
            out.append({'s': [str(s[0]), round(float(s[1]), 2)],
                        'e': [str(e[0]), round(float(e[1]), 2)]})
        except (TypeError, ValueError):
            continue
    return out


def _to_sr_levels(value):
    """请求体中的压力/支撑位 → 保留两位小数的数字列表（非法值抛 ValueError）。"""
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > 10:
        raise ValueError('resistance/support 须为不超过 10 个元素的数组')
    out = []
    for x in value:
        try:
            f = float(x)
        except (TypeError, ValueError):
            raise ValueError('resistance/support 须为数字数组且不超过 10 个')
        if not math.isfinite(f):
            raise ValueError('resistance/support 须为数字数组且不超过 10 个')
        out.append(round(f, 2))
    return out


def _to_trend_lines(value):
    """请求体中的趋势线 → [{s:[日期,价格], e:[日期,价格]}]（非法值抛 ValueError）。"""
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > 10:
        raise ValueError('trend_lines 须为不超过 10 个元素的数组')
    out = []
    for item in value:
        if not isinstance(item, dict):
            raise ValueError('trend_lines 元素须为 {s:[日期,价格],e:[日期,价格]}')
        pts = []
        for key in ('s', 'e'):
            p = item.get(key)
            if not (isinstance(p, list) and len(p) == 2):
                raise ValueError('trend_lines 元素须为 {s:[日期,价格],e:[日期,价格]}')
            d = str(p[0]).strip()
            try:
                datetime.strptime(d, '%Y-%m-%d')
            except ValueError:
                raise ValueError('趋势线日期须为 YYYY-MM-DD')
            try:
                f = float(p[1])
            except (TypeError, ValueError):
                raise ValueError('趋势线价格须为数字')
            if not math.isfinite(f) or f <= 0:
                raise ValueError('趋势线价格须为大于0的数字')
            pts.append([d, round(f, 2)])
        out.append({'s': pts[0], 'e': pts[1]})
    return out


# 均线斜率线支持的均线类型
_SLOPE_LINE_TYPES = ('dayk', 'ma5', 'ma10', 'ma20', 'ma30', 'ma60')


def _parse_slope_lines(value):
    """TEXT(JSON) → 均线斜率线列表。

    兼容 {"data":[{line_type,start_date,end_date,slope}]} 与直接数组两种格式，
    NULL/空/非法值返回空数组。
    """
    if not value:
        return []
    try:
        obj = json.loads(value)
    except (TypeError, ValueError):
        return []
    arr = obj.get('data') if isinstance(obj, dict) else obj
    if not isinstance(arr, list):
        return []
    out = []
    for item in arr[:50]:
        if not isinstance(item, dict):
            continue
        lt = str(item.get('line_type') or '').strip().lower()
        sd = str(item.get('start_date') or '').strip()
        ed = str(item.get('end_date') or '').strip()
        if lt not in _SLOPE_LINE_TYPES:
            continue
        try:
            datetime.strptime(sd, '%Y-%m-%d')
            datetime.strptime(ed, '%Y-%m-%d')
            slope = float(item.get('slope'))
        except (TypeError, ValueError):
            continue
        if not math.isfinite(slope):
            continue
        out.append({'line_type': lt, 'start_date': sd, 'end_date': ed,
                    'slope': round(slope, 6)})
    return out


def _to_slope_lines(value):
    """请求体中的均线斜率线 → 规范化列表（非法值抛 ValueError）。"""
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > 50:
        raise ValueError('slope_lines 须为不超过 50 个元素的数组')
    out = []
    for item in value:
        if not isinstance(item, dict):
            raise ValueError('slope_lines 元素须为 {line_type,start_date,end_date,slope}')
        lt = str(item.get('line_type') or '').strip().lower()
        if lt not in _SLOPE_LINE_TYPES:
            raise ValueError('line_type 须为 dayk/ma5/ma10/ma20/ma30/ma60')
        sd = str(item.get('start_date') or '').strip()
        ed = str(item.get('end_date') or '').strip()
        try:
            datetime.strptime(sd, '%Y-%m-%d')
            datetime.strptime(ed, '%Y-%m-%d')
        except ValueError:
            raise ValueError('斜率线日期须为 YYYY-MM-DD')
        if ed <= sd:
            raise ValueError('斜率线终点日期须晚于起点日期')
        try:
            slope = float(item.get('slope'))
        except (TypeError, ValueError):
            raise ValueError('slope 须为数字')
        if not math.isfinite(slope):
            raise ValueError('slope 须为有限数字')
        out.append({'line_type': lt, 'start_date': sd, 'end_date': ed,
                    'slope': round(slope, 6)})
    return out


def _save_line_fields(table, ts_code, data):
    """按请求体中出现的字段增量写入压力/支撑/趋势/斜率线。

    table 仅允许内部常量（stock_line_t / etf_line_t）；
    请求体未携带的字段保持数据库原值，避免不同入口互相清空。
    数据库连接失败抛 RuntimeError，字段非法抛 ValueError。
    """
    fields = {}
    if 'resistance' in data:
        fields['resistance_levels'] = json.dumps(
            _to_sr_levels(data.get('resistance')), separators=(',', ':'))
    if 'support' in data:
        fields['support_levels'] = json.dumps(
            _to_sr_levels(data.get('support')), separators=(',', ':'))
    if 'trend_lines' in data:
        fields['trend_lines'] = json.dumps(
            _to_trend_lines(data.get('trend_lines')), separators=(',', ':'))
    if 'forecast_lines' in data:
        # 预测线与趋势线数据结构一致：{s:[日期,价格], e:[日期,价格]}
        fields['forecast_lines'] = json.dumps(
            _to_trend_lines(data.get('forecast_lines')), separators=(',', ':'))
    if 'slope_lines' in data:
        fields['slope_lines'] = json.dumps(
            {'data': _to_slope_lines(data.get('slope_lines'))}, separators=(',', ':'))
    if not fields:
        return
    conn = get_mysql_connection()
    if not conn:
        raise RuntimeError('数据库连接失败')
    try:
        with conn.cursor() as cur:
            cols = ['ts_code'] + list(fields.keys())
            sql = "INSERT INTO %s (%s) VALUES (%s) ON DUPLICATE KEY UPDATE %s" % (
                table,
                ', '.join(cols),
                ', '.join(['%s'] * len(cols)),
                ', '.join('%s = VALUES(%s)' % (c, c) for c in fields.keys()),
            )
            cur.execute(sql, [ts_code] + list(fields.values()))
            conn.commit()
    finally:
        close_connection(conn)


# 可叠加到个股K线上的指数 MA5（key → (ts_code, 名称)）
_INDEX_MA5_MAP = {
    'szzs': ('000001.SH', '上证指数'),
    'kc50': ('000688.SH', '科创50'),
    'zzqz': ('000985.CSI', '中证全指'),
    'cyb': ('399006.SZ', '创业板'),
}


@app.route('/api/index_ma5')
def api_index_ma5():
    """功能：返回指定指数最近约 600 个交易日的 MA5，供个股K线叠加展示。

    方法：GET
    参数：query/body 参数 key
    返回：JSON {ok, key, name, dates, ma5, error}"""
    key = (request.args.get('key') or '').strip()
    if key not in _INDEX_MA5_MAP:
        return jsonify({'ok': False, 'error': 'key 须为 szzs / kc50 / zzqz / cyb'}), 400
    ts_code, name = _INDEX_MA5_MAP[key]

    rows_full = query_db("""
        SELECT trade_date, close FROM stock_index_daily_t
        WHERE ts_code = %s ORDER BY trade_date DESC LIMIT 600
    """, (ts_code,))
    rows_recent = query_db("""
        SELECT trade_date, close FROM index_daily_t
        WHERE ts_code = %s ORDER BY trade_date DESC LIMIT 600
    """, (ts_code,))
    if rows_full is None and rows_recent is None:
        return jsonify({'ok': False, 'error': '数据库连接失败'}), 500

    merged = {}
    for r in (rows_recent or []):
        merged[_fmt_date(r['trade_date'])] = float(r['close'])
    for r in (rows_full or []):          # stock_index_daily_t 历史更长，优先
        merged[_fmt_date(r['trade_date'])] = float(r['close'])

    dates = sorted(merged)[-600:]
    closes = [merged[d] for d in dates]
    ma5 = []
    for i in range(len(dates)):
        if i < 4:
            ma5.append(None)
        else:
            ma5.append(round(sum(closes[i - 4:i + 1]) / 5, 2))

    return jsonify({'ok': True, 'key': key, 'name': name, 'dates': dates, 'ma5': ma5})


def _to_stock_ts_code(code):
    """6 位代码 / sh600000 / 600000.SH → 600000.SH（stock_daily_t 口径）。"""
    s = str(code or '').strip().upper()
    m = re.match(r'^(?:SH|SZ|BJ)?(\d{6})(?:\.(SH|SZ|BJ))?$', s)
    if not m:
        return s
    digits, suffix = m.group(1), m.group(2)
    if not suffix:
        if digits[0] == '6':
            suffix = 'SH'
        elif digits[0] == '4' or digits[:2] in ('83', '87', '92', '88'):
            suffix = 'BJ'
        else:
            suffix = 'SZ'
    return f'{digits}.{suffix}'


def _resolve_ma_target(raw):
    """功能：把【均线对比】输入的名称/代码解析为标的。

    方法：代码优先在 stock_info_t / etf_basic_t 中匹配；名称先精确后包含匹配；
    股票优先于 ETF，命中多个时返回候选列表让用户细化输入。
    返回：(ts_code, 名称, 类型 stock/etf, 候选列表)"""
    s = str(raw or '').strip()
    if not s:
        return None, None, None, []
    m = re.match(r'^(?:SH|SZ|BJ)?(\d{6})(?:\.(SH|SZ|BJ))?$', s.upper())
    if m:                                          # 6 位代码：股票 → ETF
        like = m.group(1) + '.%'
        rows = query_db("SELECT ts_code, stock_name FROM stock_info_t "
                        "WHERE ts_code LIKE %s LIMIT 1", (like,)) or []
        if rows:
            return rows[0]['ts_code'], rows[0]['stock_name'], 'stock', []
        rows = query_db("SELECT ts_code, csname FROM etf_basic_t "
                        "WHERE ts_code LIKE %s LIMIT 1", (like,)) or []
        if rows:
            return rows[0]['ts_code'], rows[0]['csname'], 'etf', []
        return None, None, None, []

    for table, name_col, kind in (('stock_info_t', 'stock_name', 'stock'),
                                  ('etf_basic_t', 'csname', 'etf')):
        for pattern in ('%s', '%%%s%%'):
            rows = query_db(f"SELECT ts_code, {name_col} AS name FROM {table} "
                            f"WHERE {name_col} LIKE %s LIMIT 20",
                            (pattern % s,)) or []
            if len(rows) == 1:
                return rows[0]['ts_code'], rows[0]['name'], kind, []
            if rows:
                return None, None, None, rows
    return None, None, None, []


@app.route('/api/stock_search')
def api_stock_search():
    """功能：股票名称/代码联想（智能分析输入框）。

    方法：GET
    参数：kw（代码或名称片段）
    返回：JSON {items:[{ts_code, name, code}]}"""
    kw = (request.args.get('kw') or '').strip()
    if not kw:
        return jsonify({'items': []})
    kw_up = kw.upper()
    # 兼容 sh600000 / sz300750 / bj920806 这类前缀写法
    m = re.fullmatch(r'(SH|SZ|BJ)(\d{6})', kw_up)
    if m:
        kw_up = m.group(2) + '.' + m.group(1)
    conn = get_mysql_connection()
    if not conn:
        return jsonify({'items': []})
    try:
        cur = conn.cursor()
        try:
            if re.fullmatch(r'\d{6}', kw_up):
                cur.execute("SELECT ts_code, stock_name FROM stock_info_t "
                            "WHERE ts_code LIKE %s ORDER BY ts_code LIMIT 10", (kw_up + '.%',))
            elif re.fullmatch(r'\d{6}\.(SH|SZ|BJ)', kw_up):
                cur.execute("SELECT ts_code, stock_name FROM stock_info_t "
                            "WHERE ts_code LIKE %s ORDER BY ts_code LIMIT 10", (kw_up + '%',))
            else:
                cur.execute("SELECT ts_code, stock_name FROM stock_info_t "
                            "WHERE stock_name LIKE %s "
                            "ORDER BY (stock_name LIKE %s) DESC, ts_code LIMIT 10",
                            ('%' + kw + '%', kw + '%'))
            rows = cur.fetchall() or []
        finally:
            cur.close()
    finally:
        close_connection(conn)
    return jsonify({'items': [{'ts_code': r['ts_code'], 'name': r['stock_name'],
                               'code': str(r['ts_code']).split('.')[0]} for r in rows]})


@app.route('/api/ma_compare_search')
def api_ma_compare_search():
    """功能：【均线对比】输入框名称联想，按关键字返回股票与 ETF 候选。

    方法：GET
    参数：kw（代码或名称片段）
    返回：JSON {ok, items:[{ts_code, name, kind, label}]}"""
    kw = (request.args.get('kw') or '').strip()
    if not kw:
        return jsonify({'ok': True, 'items': []})
    like, prefix = f'%{kw}%', f'{kw}%'
    items, seen = [], set()
    for table, name_col, kind in (('stock_info_t', 'stock_name', 'stock'),
                                  ('etf_basic_t', 'csname', 'etf')):
        rows = query_db(f"SELECT ts_code, {name_col} AS name FROM {table} "
                        f"WHERE ts_code LIKE %s OR {name_col} LIKE %s "
                        f"ORDER BY ({name_col} LIKE %s) DESC, ts_code LIMIT 6",
                        (like, like, prefix)) or []
        for r in rows:
            if r['ts_code'] in seen:
                continue
            seen.add(r['ts_code'])
            items.append({'ts_code': r['ts_code'], 'name': r['name'], 'kind': kind,
                          'label': f"{r['name']} {r['ts_code']}"})
    return jsonify({'ok': True, 'items': items[:12]})


@app.route('/api/stock_ma_overlay')
def api_stock_ma_overlay():
    """功能：返回任意股票/ETF 最近约 600 个交易日的 MA5/MA30，供K线图【均线对比】叠加展示。

    方法：GET
    参数：query/body 参数 code（股票/ETF 代码或名称）、ma（5 / 30）
    返回：JSON {ok, ts_code, stock_name, kind, ma, dates, values, error}"""
    raw = (request.args.get('code') or '').strip()
    ma = (request.args.get('ma') or '5').strip()
    if not raw:
        return jsonify({'ok': False, 'error': '缺少 code 参数'}), 400
    if ma not in ('5', '30'):
        return jsonify({'ok': False, 'error': 'ma 须为 5 或 30'}), 400

    # 名称/代码统一解析为 ts_code（重名时要求用户输入更精确的名称或代码）
    try:
        ts_code, stock_name, kind, candidates = _resolve_ma_target(raw)
    except RuntimeError as exc:
        return jsonify({'ok': False, 'error': str(exc)}), 500
    if candidates:
        names = '、'.join(f"{c['name']}({c['ts_code']})" for c in candidates[:5])
        return jsonify({'ok': False,
                        'error': f'匹配到 {len(candidates)} 个标的（{names}），请输入更精确的名称或代码'}), 400
    if not ts_code:
        return jsonify({'ok': False, 'error': f'未找到股票/ETF：{raw}'}), 404

    # 多取 ma-1 根，保证区间首日也有完整均线值
    n = int(ma)
    table = 'etf_daily_t' if kind == 'etf' else 'stock_daily_t'
    rows = query_db(f"""
        SELECT trade_date, close FROM {table}
        WHERE ts_code = %s ORDER BY trade_date DESC LIMIT %s
    """, (ts_code, 600 + n - 1))
    if rows is None:
        return jsonify({'ok': False, 'error': '数据库连接失败'}), 500
    if not rows:
        return jsonify({'ok': False, 'error': f'未找到 {ts_code} 的日线数据'}), 404

    rows = list(reversed(rows))          # 正序
    closes = [float(r['close']) for r in rows]
    dates = [_fmt_date(r['trade_date']) for r in rows]
    values = []
    for i in range(len(closes)):
        if i < n - 1:
            values.append(None)
        else:
            values.append(round(sum(closes[i - n + 1:i + 1]) / n, 2))

    return jsonify({'ok': True, 'ts_code': ts_code, 'stock_name': stock_name, 'kind': kind, 'ma': n,
                    'dates': dates[-600:], 'values': values[-600:]})


@app.route('/api/stock_sr_levels')
def api_get_stock_sr_levels():
    """功能：读取某只股票保存在 stock_line_t 中的压力位/支撑位/趋势线。

    方法：GET
    参数：query/body 参数 code
    返回：JSON {ok, resistance, support, trend_lines, forecast_lines, slope_lines, error}"""
    code = _normalize_sr_code(request.args.get('code'))
    if not code:
        return jsonify({'ok': False, 'error': 'code 必填且须为 6 位数字'}), 400

    ts_code = _resolve_sr_ts_code(code)
    if not ts_code:
        return jsonify({'ok': True, 'resistance': [], 'support': [],
                        'trend_lines': [], 'forecast_lines': [], 'slope_lines': []})

    rows = query_db("""
        SELECT resistance_levels, support_levels, trend_lines, forecast_lines, slope_lines
        FROM stock_line_t
        WHERE ts_code = %s
        LIMIT 1
    """, (ts_code,))
    if rows is None:
        return jsonify({'ok': False, 'error': '数据库连接失败'}), 500
    if not rows:
        return jsonify({'ok': True, 'resistance': [], 'support': [],
                        'trend_lines': [], 'forecast_lines': [], 'slope_lines': []})

    row = rows[0]
    return jsonify({
        'ok': True,
        'resistance': _parse_sr_levels(row['resistance_levels']),
        'support': _parse_sr_levels(row['support_levels']),
        'trend_lines': _parse_trend_lines(row['trend_lines']),
        'forecast_lines': _parse_trend_lines(row['forecast_lines']),
        'slope_lines': _parse_slope_lines(row['slope_lines']),
    })


@app.route('/api/stock_sr_levels', methods=['POST'])
def api_save_stock_sr_levels():
    """功能：保存用户调整后的压力位、支撑位、趋势线与均线斜率线到 stock_line_t（按股票代码唯一）。

    方法：POST
    参数：query/body 参数 code
    返回：JSON {ok, error}"""
    data = request.get_json(silent=True) or {}
    code = _normalize_sr_code(data.get('code'))
    if not code:
        return jsonify({'ok': False, 'error': 'code 必填且须为 6 位数字'}), 400

    ts_code = _resolve_sr_ts_code(code)
    if not ts_code:
        app.logger.warning('stock_sr_levels: 未找到 %s 的行情行，跳过保存', code)
        return jsonify({'ok': True})

    try:
        _save_line_fields('stock_line_t', ts_code, data)
    except (TypeError, ValueError) as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    except RuntimeError as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    except Exception as e:
        app.logger.warning('stock_sr_levels 保存失败: %s', e)
        return jsonify({'ok': False, 'error': str(e)}), 500
    return jsonify({'ok': True})


@app.route('/api/etf_line_levels')
def api_get_etf_line_levels():
    """功能：读取某只 ETF 保存在 etf_line_t 中的压力位/支撑位/趋势线/均线斜率线。

    方法：GET
    参数：query/body 参数 code
    返回：JSON {ok, resistance, support, trend_lines, forecast_lines, slope_lines, error}"""
    code = _normalize_sr_code(request.args.get('code'))
    if not code:
        return jsonify({'ok': False, 'error': 'code 必填且须为 6 位数字'}), 400
    ts_code = _resolve_etf_ts_code(code)
    if not ts_code:
        return jsonify({'ok': True, 'resistance': [], 'support': [],
                        'trend_lines': [], 'forecast_lines': [], 'slope_lines': []})

    rows = query_db("""
        SELECT resistance_levels, support_levels, trend_lines, forecast_lines, slope_lines
        FROM etf_line_t
        WHERE ts_code = %s
        LIMIT 1
    """, (ts_code,))
    if rows is None:
        return jsonify({'ok': False, 'error': '数据库连接失败'}), 500
    if not rows:
        return jsonify({'ok': True, 'resistance': [], 'support': [],
                        'trend_lines': [], 'forecast_lines': [], 'slope_lines': []})

    row = rows[0]
    return jsonify({
        'ok': True,
        'resistance': _parse_sr_levels(row['resistance_levels']),
        'support': _parse_sr_levels(row['support_levels']),
        'trend_lines': _parse_trend_lines(row['trend_lines']),
        'forecast_lines': _parse_trend_lines(row['forecast_lines']),
        'slope_lines': _parse_slope_lines(row['slope_lines']),
    })


@app.route('/api/etf_line_levels', methods=['POST'])
def api_save_etf_line_levels():
    """功能：保存用户调整后的 ETF 压力位、支撑位、趋势线与均线斜率线到 etf_line_t。

    方法：POST
    参数：query/body 参数 code
    返回：JSON {ok, error}"""
    data = request.get_json(silent=True) or {}
    code = _normalize_sr_code(data.get('code'))
    if not code:
        return jsonify({'ok': False, 'error': 'code 必填且须为 6 位数字'}), 400

    ts_code = _resolve_etf_ts_code(code)
    if not ts_code:
        app.logger.warning('etf_line_levels: 未找到 %s 的 ETF 基础信息，跳过保存', code)
        return jsonify({'ok': True})

    try:
        _save_line_fields('etf_line_t', ts_code, data)
    except (TypeError, ValueError) as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    except RuntimeError as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    except Exception as e:
        app.logger.warning('etf_line_levels 保存失败: %s', e)
        return jsonify({'ok': False, 'error': str(e)}), 500
    return jsonify({'ok': True})


@app.route('/api/selected_stocks')
def api_selected_stocks():
    """功能：去重返回所有被策略选中过的股票（详情页无导航上下文时的兜底列表）。

    方法：GET
    参数：无
    返回：JSON {stocks, error}"""
    rows = query_db("""
        SELECT ts_code, MAX(stock_name) AS stock_name
        FROM strategy_selected_stock_daily_t
        GROUP BY ts_code
        ORDER BY ts_code
    """)
    if rows is None:
        return jsonify({'error': '数据库连接失败'}), 500
    return jsonify({'stocks': [{'ts_code': r['ts_code'],
                                'stock_name': r['stock_name']} for r in rows]})


@app.route('/api/sss_batch', methods=['POST'])
def api_sss_batch():
    """功能：批量计算股票短期强弱评分（SSS 5 维指标）。

    方法：POST
    参数：query/body 参数 codes
    返回：JSON {scores}

    请求体：{"codes": ["000001.SZ", ...]}
        响应：{"scores": {"000001.SZ": {"composite": 56.8, "rps": 83.1, ...}, ...}}
    仅做请求转发，业务逻辑由 module_stock_short_strength 封装。"""
    data = request.get_json(silent=True) or {}
    codes = data.get('codes') or []
    if not codes or not isinstance(codes, list):
        return jsonify({'scores': {}})

    from module_stock_short_strength import (
        fetch_one, fetch_benchmark, safe_pct_change, calc_all_scores,
        PARAMS,
    )

    # 基准只取一次
    try:
        bm = fetch_benchmark(PARAMS['benchmark'], days=PARAMS['lookback'] + 60)
        bm_ret = safe_pct_change(bm, PARAMS['lookback'])
    except Exception:
        bm_ret = float('nan')

    scores = {}
    for code in codes[:200]:   # 上限 200 只，防止过大请求
        code = (code or '').strip()
        if not code:
            continue
        try:
            df = fetch_one(code, days=PARAMS['lookback'] + 60)
            r = calc_all_scores(df, bm_ret, code=code)
            scores[code] = {
                'composite': round(r.composite, 1) if r.composite is not None else None,
                'rps': round(r.rps, 1) if r.rps is not None else None,
                'vpvr': round(r.vpvr, 1) if r.vpvr is not None else None,
                'trend': round(r.trend, 1) if r.trend is not None else None,
                'msr': round(r.msr, 1) if r.msr is not None else None,
                'mfi': round(r.mfi, 1) if r.mfi is not None else None,
                'level': r.level,
            }
        except Exception:
            scores[code] = None
    return jsonify({'scores': scores})


# ---------------------------------------------------------------------------
# 新建策略页面与提交接口
# ---------------------------------------------------------------------------

STRATEGY_DESC_DIR = os.path.join(BASE_DIR, 'pages', 'strategy_description')


@app.route('/strategy/new')
def page_strategy_new():
    """功能：新建策略兼容入口：已合并进选股策略父页面，重定向到页内锚点。

    方法：GET
    参数：无
    返回：302 重定向到 /strategy#new-strategy"""
    return redirect('/strategy#new-strategy')


@app.route('/strategy/my')
def page_strategy_my():
    """功能：我的策略兼容入口：已合并进选股策略父页面，重定向到页内锚点。

    方法：GET
    参数：无
    返回：302 重定向到 /strategy#my-strategy"""
    return redirect('/strategy#my-strategy')


@app.route('/strategy/summary')
def page_strategy_summary():
    """功能：高胜率短线选股策略总结（方法论总结页，非数据实盘回测报告）。

    方法：GET
    参数：无
    返回：HTML 页面 pages/高胜率短线选股策略总结.html"""
    return send_from_directory(PAGE_DIR, '高胜率短线选股策略总结.html')


@app.route('/industry-heat')
def page_industry_heat():
    """功能：股票行业短线热度分析页面。

    方法：GET
    参数：无
    返回：HTML 页面 pages/行业热度.html"""
    return send_from_directory(PAGE_DIR, '行业热度.html')


# 行业热度榜排除的标签类板块：它们不是真实行业（资金面标签/机构重仓/基金重仓），
# 成分股占比过大，会把真实行业的排名整体挤下去
HEAT_EXCLUDED_BOARDS = ('资金面标签', '机构重仓', '基金重仓')


def _load_industry_whitelist():
    """加载东方财富行业板块/行业板块.csv 的板块名白名单（页面展示与 API 查询共用）。

    文件里是东财原始板块名，需按合并规则（module_industry_tag_merge）转换为库内
    stock_dfcf_industry_t.board_name 的合并口径，否则合并后的板块会被整批过滤掉。
    文件不存在时返回 None（不过滤）。"""
    import csv as _csv
    csv_path = os.path.join(app.root_path, '东方财富行业板块', '行业板块.csv')
    if not os.path.exists(csv_path):
        return None
    names = set()
    with open(csv_path, encoding='utf-8-sig') as f:
        for row in _csv.DictReader(f):
            nm = (row.get('board_name') or '').strip()
            if nm:
                names.add(merge_tag(nm))
    return names or None


@app.route('/api/industry_heat')
def api_industry_heat():
    """功能：行业短线热度分析数据 API。

    方法：GET
    参数：query/body 参数 trade_date、board_name、sort、order
    返回：JSON {trade_date, dates, rows, total, error}

    Query params:
          - trade_date: 交易日（YYYYMMDD），默认取最新有数据日
          - board_name: 板块名称筛选（模糊匹配）
          - sort: 排序字段（默认 heat_score 倒序）
          - order: asc/desc（默认 desc）"""
    from module_mysql_connection import get_mysql_connection, close_connection

    trade_date = request.args.get('trade_date', '').strip()
    board_name = request.args.get('board_name', '').strip()
    sort_key = request.args.get('sort', 'heat_score')
    order = 'ASC' if request.args.get('order', 'desc').lower() == 'asc' else 'DESC'

    # 允许排序的列白名单
    sort_whitelist = {
        'stock_count', 'turnover_ratio', 'up_down_ratio', 'up_over_8pct',
        'down_over_5pct', 'pct_median', 'up_ratio', 'avg_short_strength',
        'heat_score', 'board_name',
    }
    if sort_key not in sort_whitelist:
        sort_key = 'heat_score'

    conn = get_mysql_connection()
    if not conn:
        return jsonify({'error': '数据库连接失败'}), 500
    try:
        with conn.cursor() as cur:
            # 若未指定日期，取最新有数据日
            if not trade_date:
                cur.execute('SELECT MAX(trade_date) d FROM industry_heat_daily_t')
                row = cur.fetchone()
                trade_date = row['d'] if row else ''

            if not trade_date:
                return jsonify({'trade_date': '', 'rows': [], 'total': 0})

            sql = ("SELECT trade_date, board_name, stock_count, turnover_ratio, "
                   "up_down_ratio, up_over_8pct, down_over_5pct, "
                   "pct_median, up_ratio, avg_short_strength, heat_score "
                   "FROM industry_heat_daily_t "
                   "WHERE trade_date = %s")
            params = [trade_date]

            # 只统计行业板块.csv 白名单内的行业
            wl = _load_industry_whitelist()
            if wl is not None:
                placeholders = ','.join(['%s'] * len(wl))
                sql += f" AND board_name IN ({placeholders})"
                params.extend(wl)

            if board_name:
                sql += " AND board_name LIKE %s"
                params.append(f'%{board_name}%')

            # 标签类板块（资金面标签/机构重仓/基金重仓）不参与行业热度榜
            sql += " AND board_name NOT IN (%s,%s,%s)"
            params.extend(HEAT_EXCLUDED_BOARDS)

            sql += f" ORDER BY `{sort_key}` {order}, board_name ASC"
            cur.execute(sql, params)
            rows = cur.fetchall()

            # 可用交易日列表
            cur.execute("SELECT DISTINCT trade_date FROM industry_heat_daily_t "
                        "ORDER BY trade_date DESC LIMIT 30")
            dates = [r['trade_date'] for r in cur.fetchall()]

        return jsonify({
            'trade_date': trade_date,
            'dates': dates,
            'rows': rows,
            'total': len(rows),
        })
    finally:
        close_connection(conn)


@app.route('/api/industry_heat_high_mark')
def api_industry_heat_high_mark():
    """功能：行业热度页「高标」卡片：近 10 个交易日涨幅 > 40% 或跌幅 > 30% 的股票。

    方法：GET
    参数：无
    返回：JSON {trade_date, base_date, rows, total, error}

    口径：近 10 个交易日涨跌幅 = 最新前复权收盘价 / 10 个交易日前前复权收盘价 - 1，
              前复权价 = close × qfq_adj_factor。
        排除：ST 股（名称含 ST）与最新交易日总市值 < 50 亿（total_mv < 500,000 万元）。
        返回按近 10 日涨跌幅倒序（前端每页最多 15 只）。"""
    from module_mysql_connection import get_mysql_connection, close_connection

    conn = get_mysql_connection()
    if not conn:
        return jsonify({'error': '数据库连接失败'}), 500
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT DISTINCT trade_date FROM stock_daily_t "
                        "ORDER BY trade_date DESC LIMIT 11")
            dates = [r['trade_date'] for r in cur.fetchall()]
            if len(dates) < 11:
                return jsonify({'trade_date': dates[0] if dates else '',
                                'base_date': '', 'rows': [], 'total': 0,
                                'error': '交易日数据不足 11 天'})
            latest, base = dates[0], dates[-1]
            cur.execute(
                "SELECT l.ts_code, s.stock_name, s.industry, l.close, "
                "       (l.close * l.qfq_adj_factor) / "
                "       (b.close * b.qfq_adj_factor) - 1 AS ret "
                "FROM stock_daily_t l "
                "JOIN stock_daily_t b ON l.ts_code = b.ts_code "
                "LEFT JOIN stock_info_t s "
                "  ON l.ts_code COLLATE utf8mb4_unicode_ci = s.ts_code COLLATE utf8mb4_unicode_ci "
                "JOIN stock_daily_basic_info_t m "
                "  ON l.ts_code COLLATE utf8mb4_unicode_ci = m.ts_code COLLATE utf8mb4_unicode_ci "
                " AND m.trade_date = l.trade_date "
                "WHERE l.trade_date = %s AND b.trade_date = %s "
                "  AND l.qfq_adj_factor IS NOT NULL AND b.qfq_adj_factor IS NOT NULL "
                "  AND l.close > 0 AND b.close > 0 "
                "  AND m.total_mv >= 500000 "
                "  AND (s.stock_name IS NULL OR s.stock_name NOT LIKE '%%ST%%') "
                "  AND ((l.close * l.qfq_adj_factor) / "
                "       (b.close * b.qfq_adj_factor) - 1 > 0.40 "
                "    OR (l.close * l.qfq_adj_factor) / "
                "       (b.close * b.qfq_adj_factor) - 1 < -0.30) "
                "ORDER BY ret DESC", (latest, base))
            raw = cur.fetchall()
        rows = []
        for r in raw:
            ret = float(r['ret'] or 0) * 100
            rows.append({
                'ts_code': r['ts_code'],
                'stock_name': r['stock_name'] or '',
                'industry': r['industry'] or '',
                'close': float(r['close']) if r['close'] is not None else None,
                'ret_pct': round(ret, 2),
            })
        return jsonify({'trade_date': latest, 'base_date': base,
                        'rows': rows, 'total': len(rows)})
    finally:
        close_connection(conn)


@app.route('/api/industry_heat_limit_up_down')
def api_industry_heat_limit_up_down():
    """功能：行业热度页「当日涨/跌停」卡片：最新交易日达到指定涨跌停阈值的股票列表。

    方法：GET
    参数：无
    返回：JSON {trade_date, limit_up_count, limit_down_count, rows, total, error}

    判定口径：当日收盘价 / 前收盘价，上证主板与深证主板 >109% 为涨停、<91% 为跌停；
    创业板与科创板 >119% 为涨停、<81% 为跌停。代码前缀 60/00 为主板，30 为创业板，
    68 为科创板；使用严格大于/小于，不包含北交所。"""
    conn = get_mysql_connection()
    if not conn:
        return jsonify({'error': '数据库连接失败'}), 500
    try:
        with conn.cursor() as cur:
            cur.execute('SELECT MAX(trade_date) AS d FROM stock_daily_t')
            row = cur.fetchone()
            trade_date = row['d'] if row else ''
            if not trade_date:
                return jsonify({'trade_date': '', 'limit_up_count': 0,
                                'limit_down_count': 0, 'rows': [], 'total': 0,
                                'error': '暂无行情数据'})
            cur.execute(
                "SELECT d.ts_code, s.stock_name, s.industry, d.close, d.pre_close, "
                "       d.close / d.pre_close AS close_ratio, b.total_mv, "
                "       CASE "
                "         WHEN d.ts_code LIKE '30%%.SZ' THEN '创业板' "
                "         WHEN d.ts_code LIKE '68%%.SH' THEN '科创板' "
                "         WHEN d.ts_code LIKE '60%%.SH' THEN '上证主板' "
                "         ELSE '深证主板' END AS board_name, "
                "       CASE "
                "         WHEN ((d.ts_code LIKE '60%%.SH' OR d.ts_code LIKE '00%%.SZ') "
                "               AND d.close / d.pre_close > 1.09) "
                "           OR ((d.ts_code LIKE '30%%.SZ' OR d.ts_code LIKE '68%%.SH') "
                "               AND d.close / d.pre_close > 1.19) "
                "         THEN '涨停' ELSE '跌停' END AS limit_type "
                "FROM stock_daily_t d "
                "LEFT JOIN stock_info_t s "
                "  ON d.ts_code COLLATE utf8mb4_unicode_ci = s.ts_code COLLATE utf8mb4_unicode_ci "
                "LEFT JOIN stock_daily_basic_info_t b "
                "  ON d.ts_code COLLATE utf8mb4_unicode_ci = b.ts_code COLLATE utf8mb4_unicode_ci "
                " AND d.trade_date = b.trade_date "
                "WHERE d.trade_date = %s AND d.close > 0 AND d.pre_close > 0 "
                "  AND (((d.ts_code LIKE '60%%.SH' OR d.ts_code LIKE '00%%.SZ') "
                "        AND (d.close / d.pre_close > 1.09 OR d.close / d.pre_close < 0.91)) "
                "    OR ((d.ts_code LIKE '30%%.SZ' OR d.ts_code LIKE '68%%.SH') "
                "        AND (d.close / d.pre_close > 1.19 OR d.close / d.pre_close < 0.81))) "
                "ORDER BY close_ratio DESC", (trade_date,))
            raw = cur.fetchall()
        rows = []
        for r in raw:
            ratio = float(r['close_ratio'])
            rows.append({
                'ts_code': r['ts_code'],
                'stock_name': r['stock_name'] or '',
                'limit_type': r['limit_type'],
                'board_name': r['board_name'],
                'industry': r['industry'] or '',
                'close': float(r['close']),
                'pre_close': float(r['pre_close']),
                'pct_chg': round((ratio - 1) * 100, 2),
                # stock_daily_basic_info_t.total_mv 单位为万元，页面展示亿元
                'total_mv': (round(float(r['total_mv']) / 10000, 2)
                             if r['total_mv'] is not None else None),
            })
        up_count = sum(1 for r in rows if r['limit_type'] == '涨停')
        return jsonify({'trade_date': trade_date,
                        'limit_up_count': up_count,
                        'limit_down_count': len(rows) - up_count,
                        'rows': rows, 'total': len(rows)})
    finally:
        close_connection(conn)


# 连板回看交易日数：最长统计到 12 连板，多留几日缓冲
LIMIT_UP_STREAK_LOOKBACK = 20


def _limit_up_board(ts_code):
    """按代码前缀返回板块名与涨停阈值；北交所等不参与连板统计时返回 (None, None)。"""
    if ts_code.endswith('.SH') and ts_code.startswith('68'):
        return '科创板', 0.19
    if ts_code.endswith('.SZ') and ts_code.startswith('30'):
        return '创业板', 0.19
    if ts_code.endswith('.SH') and ts_code.startswith('60'):
        return '上证主板', 0.09
    if ts_code.endswith('.SZ') and ts_code.startswith('00'):
        return '深证主板', 0.09
    return None, None


@app.route('/api/industry_heat_limit_up_streak')
def api_industry_heat_limit_up_streak():
    """功能：行业热度页「连板」二级页面：统计截至最新交易日的连续涨停（连板）股票。

    方法：GET
    参数：无
    返回：JSON {trade_date, max_streak, counts, rows, total, error}

    判定口径：连板 = 连续若干交易日「当日涨幅 > 该板块涨停阈值」，
    主板（60/00）> 9%，创业板（30）与科创板（68）> 19%（与「当日涨/跌停」卡片一致），
    北交所不参与；涨幅按 stock_daily_t 的 close / pre_close - 1 计算。
    连板期间任一交易日停牌（无行情）或涨幅未过阈值即中断；
    仅返回 streak >= 2 的股票，streak 为截至最新交易日的连续涨停天数。"""
    conn = get_mysql_connection()
    if not conn:
        return jsonify({'error': '数据库连接失败'}), 500
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT DISTINCT trade_date FROM stock_daily_t "
                        "ORDER BY trade_date DESC LIMIT %s", (LIMIT_UP_STREAK_LOOKBACK,))
            dates = [r['trade_date'] for r in cur.fetchall()]
            if not dates:
                return jsonify({'trade_date': '', 'max_streak': 0, 'counts': {},
                                'rows': [], 'total': 0, 'error': '暂无行情数据'})
            trade_date = dates[0]
            # 第一步：只筛出最新交易日的涨停候选股（按板块阈值），避免把全市场窗口行情拉回 Python
            cur.execute(
                "SELECT ts_code, close, pre_close FROM stock_daily_t "
                "WHERE trade_date = %s AND close > 0 AND pre_close > 0",
                (trade_date,))
            cand = []
            for r in cur.fetchall():
                board, threshold = _limit_up_board(r['ts_code'])
                if not board:
                    continue
                if float(r['close']) / float(r['pre_close']) - 1 > threshold:
                    cand.append(r['ts_code'])

            # 第二步：仅取候选股在回看窗口内的行情，按股票聚合成 {代码: {日期: 涨幅}}
            series = {}
            closes = {}
            if cand:
                ph = ','.join(['%s'] * len(cand))
                cur.execute(
                    f"SELECT ts_code, trade_date, close, pre_close FROM stock_daily_t "
                    f"WHERE ts_code IN ({ph}) AND trade_date >= %s "
                    f"AND close > 0 AND pre_close > 0",
                    cand + [dates[-1]])
                for r in cur.fetchall():
                    code = r['ts_code']
                    series.setdefault(code, {})[r['trade_date']] = \
                        float(r['close']) / float(r['pre_close']) - 1
                    closes.setdefault(code, {})[r['trade_date']] = float(r['close'])

            # 从最新交易日往前数连续涨停天数
            streaks = {}
            for code, by_date in series.items():
                board, threshold = _limit_up_board(code)
                if not board or trade_date not in by_date:
                    continue
                n = 0
                for d in dates:
                    pct = by_date.get(d)
                    if pct is None or pct <= threshold:
                        break
                    n += 1
                if n >= 2:
                    streaks[code] = n
            if not streaks:
                return jsonify({'trade_date': trade_date, 'max_streak': 0,
                                'counts': {'2': 0, '3': 0, 'ge4': 0},
                                'rows': [], 'total': 0})

            codes = list(streaks.keys())
            placeholders = ','.join(['%s'] * len(codes))
            cur.execute(
                "SELECT ts_code, stock_name, industry FROM stock_info_t "
                f"WHERE ts_code IN ({placeholders})", codes)
            info = {r['ts_code']: r for r in cur.fetchall()}
            cur.execute(
                "SELECT ts_code, total_mv FROM stock_daily_basic_info_t "
                f"WHERE trade_date = %s AND ts_code IN ({placeholders})",
                [trade_date] + codes)
            mv = {r['ts_code']: r['total_mv'] for r in cur.fetchall()}

        rows = []
        for code, n in streaks.items():
            board, _ = _limit_up_board(code)
            latest = series[code][trade_date]
            meta = info.get(code) or {}
            start_date = dates[n - 1]   # 连板首日（dates 为倒序）
            rows.append({
                'ts_code': code,
                'stock_name': meta.get('stock_name') or '',
                'industry': meta.get('industry') or '',
                'board_name': board,
                'streak': n,
                'start_date': start_date,
                'end_date': trade_date,
                'close': round(closes[code][trade_date], 2),
                'pct_chg': round(latest * 100, 2),
                # stock_daily_basic_info_t.total_mv 单位为万元，页面展示亿元
                'total_mv': (round(float(mv[code]) / 10000, 2)
                             if mv.get(code) is not None else None),
            })
        # 连板数降序，同连板数按最新涨幅降序
        rows.sort(key=lambda r: (-r['streak'], -r['pct_chg']))
        counts = {'2': sum(1 for r in rows if r['streak'] == 2),
                  '3': sum(1 for r in rows if r['streak'] == 3),
                  'ge4': sum(1 for r in rows if r['streak'] >= 4)}
        return jsonify({'trade_date': trade_date,
                        'max_streak': max(streaks.values()),
                        'counts': counts, 'rows': rows, 'total': len(rows)})
    finally:
        close_connection(conn)


# 3 日强势行业结果缓存：行情日更，60 秒内复用同一结果，避免每次刷新都扫 3 日全市场行情
_STRONG3D_CACHE = {'ts': 0.0, 'data': None}
_STRONG3D_TTL = 60


@app.route('/api/industry_heat_strong3d')
def api_industry_heat_strong3d():
    """功能：最近 3 个交易日各行业「收盘价>MA5」股票家数占比排名，3 日排名序号相加取总排名前 5。

    方法：GET
    参数：无
    返回：JSON {error}；JSON（结构见实现说明）

    计算口径：
          - 交易日取自 stock_daily_t（行情交易日）；行业映射取 stock_dfcf_industry_t（无日期、稳定）。
          - 直接用 stock_daily_t.ma5 字段判定 close > ma5（ma5 入库时已算好，个别股票为空则跳过当日）。
          - 按行业×日聚合「站稳家数/有ma5且有行情家数」占比。
          - 每天按占比从高到低排名（1 起始，同分按板块名次序），3 日排名序号相加 = 总排名（越小越强）。
          - 取总排名最小的前 5 个行业（仅统计行业板块.csv 白名单内行业）。
          - 需最近 3 个交易日数据，不足则返回空。
    备注：结果缓存 60 秒。"""
    now = time.time()
    if _STRONG3D_CACHE['data'] is not None and now - _STRONG3D_CACHE['ts'] < _STRONG3D_TTL:
        return jsonify(_STRONG3D_CACHE['data'])

    from module_mysql_connection import get_mysql_connection, close_connection
    from collections import defaultdict

    JUDGE_DAYS = 3
    TOP_N = 5

    conn = get_mysql_connection()
    if not conn:
        return jsonify({'error': '数据库连接失败'}), 500
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT DISTINCT trade_date FROM stock_daily_t "
                        "ORDER BY trade_date DESC LIMIT %s", (JUDGE_DAYS,))
            recent = [r['trade_date'] for r in cur.fetchall()][::-1]  # 升序

        base = {
            'dates': recent,
            'required_days': JUDGE_DAYS,
            'available_days': len(recent),
            'rows': [],
            'total': 0,
        }
        if len(recent) < JUDGE_DAYS:
            return jsonify(base)

        judge_dates = recent
        # 行业映射（仅白名单）；与行情表 JOIN 后直接在 SQL 侧按行业×日聚合，
        # 避免把全市场 3 日行情拉回 Python 逐行统计。
        wl = _load_industry_whitelist()
        with conn.cursor() as cur:
            ph = ','.join(['%s'] * len(recent))
            params = list(recent)
            wl_sql = ''
            if wl is not None:
                p = ','.join(['%s'] * len(wl))
                wl_sql = f" AND i.board_name IN ({p})"
                params += list(wl)
            cur.execute(
                f"SELECT i.board_name AS board_name, d.trade_date AS trade_date, "
                f"       COUNT(*) AS total, SUM(d.close > d.ma5) AS above "
                f"FROM stock_daily_t d "
                f"JOIN stock_dfcf_industry_t i "
                f"  ON i.ts_code = d.ts_code COLLATE utf8mb4_unicode_ci "
                f"WHERE d.trade_date IN ({ph}) "
                f"  AND d.close IS NOT NULL AND d.ma5 IS NOT NULL"
                f"{wl_sql} "
                f"GROUP BY i.board_name, d.trade_date",
                params)

            # 按行业×日聚合：total = 有 ma5 且有行情的家数，above = 其中收盘价>MA5 的家数
            stats = defaultdict(lambda: {d: {'total': 0, 'above': 0} for d in judge_dates})
            for r in cur.fetchall():
                board = r['board_name']
                # 标签类板块（资金面标签/机构重仓/基金重仓）不参与行业排名
                if board in HEAT_EXCLUDED_BOARDS:
                    continue
                if r['trade_date'] not in judge_dates:
                    continue
                stats[board][r['trade_date']]['total'] += int(r['total'] or 0)
                stats[board][r['trade_date']]['above'] += int(r['above'] or 0)

        # 每个行业每天占比
        ratios = {}
        for board, dm in stats.items():
            ratios[board] = {}
            for d in judge_dates:
                t = dm[d]['total']; a = dm[d]['above']
                ratios[board][d] = (a / t) if t > 0 else None

        # 每天按占比降序排名（1 起始，同分按板块名次序）
        ranks = {d: {} for d in judge_dates}
        for d in judge_dates:
            order = sorted(ratios.items(),
                           key=lambda kv: (-(kv[1][d] if kv[1][d] is not None else -1),
                                            kv[0]))
            for idx, (board, _) in enumerate(order, 1):
                ranks[d][board] = idx

        # 3 日排名序号相加 = 总排名，取前 5
        rows = []
        for board in ratios:
            total_rank = sum(ranks[d][board] for d in judge_dates)
            rows.append({
                'board_name': board,
                'ratios': [round(ratios[board][d], 4) if ratios[board][d] is not None else None
                           for d in judge_dates],
                'ranks': [ranks[d][board] for d in judge_dates],
                'total_rank': total_rank,
                'stock_count': stats[board][judge_dates[-1]]['total'],
            })
        rows.sort(key=lambda x: (x['total_rank'], x['board_name']))
        top = rows[:TOP_N]
        base['rows'] = top
        base['total'] = len(top)
        base['dates'] = judge_dates
        _STRONG3D_CACHE['ts'] = time.time()
        _STRONG3D_CACHE['data'] = base
        return jsonify(base)
    finally:
        close_connection(conn)


@app.route('/api/industry_heat_top_stocks')
def api_industry_heat_top_stocks():
    """功能：指定行业中最近 3 个交易日换手率(turnover_rate_f)最高的 5 只股票。

    方法：GET
    参数：query/body 参数 board_name
    返回：JSON {board_name, dates, rows, total, error}

    Query: board_name=板块名
        返回：JSON {board_name, dates, rows, total, error}
        换手率取 3 日均值降序取前 5。"""
    from module_mysql_connection import get_mysql_connection, close_connection
    from collections import defaultdict

    board_name = request.args.get('board_name', '').strip()
    if not board_name:
        return jsonify({'error': '缺少 board_name 参数'}), 400

    N_DAYS = 3
    TOP_N = 5
    # 页面传来的板块名可能是合并前旧口径（历史热度数据），统一转成库内合并标签再匹配
    query_board = merge_tag(board_name)
    conn = get_mysql_connection()
    if not conn:
        return jsonify({'error': '数据库连接失败'}), 500
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT DISTINCT trade_date FROM stock_daily_t "
                        "ORDER BY trade_date DESC LIMIT %s", (N_DAYS,))
            dates = [r['trade_date'] for r in cur.fetchall()][::-1]  # 升序
        if len(dates) < N_DAYS:
            return jsonify({'board_name': board_name, 'dates': dates, 'rows': [], 'total': 0})

        ph = ','.join(['%s'] * len(dates))
        with conn.cursor() as cur:
            cur.execute(f"""
                SELECT d.ts_code, s.stock_name, b.turnover_rate_f, b.trade_date
                FROM stock_dfcf_industry_t d
                JOIN stock_daily_basic_info_t b
                  ON d.ts_code COLLATE utf8mb4_unicode_ci = b.ts_code COLLATE utf8mb4_unicode_ci
                LEFT JOIN stock_info_t s
                  ON d.ts_code COLLATE utf8mb4_unicode_ci = s.ts_code COLLATE utf8mb4_unicode_ci
                WHERE d.board_name COLLATE utf8mb4_unicode_ci = %s AND b.trade_date IN ({ph})
            """, [query_board] + dates)
            data = cur.fetchall()

        # 按 ts_code 聚合 3 日换手率
        per = defaultdict(lambda: {'name': '', 'turnovers': {}})
        for r in data:
            tc = r['ts_code']
            per[tc]['name'] = r['stock_name'] or ''
            if r['turnover_rate_f'] is not None:
                per[tc]['turnovers'][r['trade_date']] = float(r['turnover_rate_f'])

        rows = []
        for tc, v in per.items():
            tvs = [v['turnovers'].get(d) for d in dates]
            valid = [x for x in tvs if x is not None]
            avg = (sum(valid) / len(valid)) if valid else None
            rows.append({
                'ts_code': tc,
                'stock_name': v['name'],
                'avg_turnover': round(avg, 4) if avg is not None else None,
                'turnovers': tvs,
            })
        rows.sort(key=lambda x: (x['avg_turnover'] if x['avg_turnover'] is not None else -1),
                  reverse=True)
        top = rows[:TOP_N]
        return jsonify({'board_name': board_name, 'dates': dates,
                        'rows': top, 'total': len(top)})
    finally:
        close_connection(conn)


@app.route('/api/industry_heat_strength_stocks')
def api_industry_heat_strength_stocks():
    """功能：指定行业在指定交易日短线强弱得分最高的 5 只股票。

    方法：GET
    参数：query/body 参数 board_name、trade_date
    返回：JSON {board_name, trade_date, rows, total, error}

    Query: board_name=板块名 & trade_date=YYYYMMDD
        返回：JSON {board_name, trade_date, rows, total, error}
        按 short_strength_score 降序取前 5。"""
    from module_mysql_connection import get_mysql_connection, close_connection

    board_name = request.args.get('board_name', '').strip()
    trade_date = request.args.get('trade_date', '').strip()
    if not board_name or not trade_date:
        return jsonify({'error': '缺少 board_name 或 trade_date 参数'}), 400

    TOP_N = 5
    conn = get_mysql_connection()
    if not conn:
        return jsonify({'error': '数据库连接失败'}), 500
    try:
        with conn.cursor() as cur:
            cur.execute(f"""
                SELECT d.ts_code, s.stock_name, h.short_strength_score
                FROM stock_dfcf_industry_t d
                JOIN stock_daily_t h
                  ON d.ts_code COLLATE utf8mb4_unicode_ci = h.ts_code COLLATE utf8mb4_unicode_ci
                LEFT JOIN stock_info_t s
                  ON d.ts_code COLLATE utf8mb4_unicode_ci = s.ts_code COLLATE utf8mb4_unicode_ci
                WHERE d.board_name COLLATE utf8mb4_unicode_ci = %s
                  AND h.trade_date = %s
                  AND h.short_strength_score IS NOT NULL
                ORDER BY h.short_strength_score DESC
                LIMIT %s
            """, (merge_tag(board_name), trade_date, TOP_N))
            data = cur.fetchall()
        rows = [{
            'ts_code': r['ts_code'],
            'stock_name': r['stock_name'] or '',
            'short_strength_score': (float(r['short_strength_score'])
                                     if r['short_strength_score'] is not None else None),
        } for r in data]
        return jsonify({'board_name': board_name, 'trade_date': trade_date,
                        'rows': rows, 'total': len(rows)})
    finally:
        close_connection(conn)


@app.route('/api/strategy_submit', methods=['POST'])
def api_strategy_submit():
    """功能：接收策略类型+名称+描述，保存为 Markdown 文件到 pages/strategy_description/ 目录。

    方法：POST
    参数：query/body 参数 type、name、description
    返回：JSON {ok, filename, error}

    请求体：{type: '条件选股'|'以股选股', name: '策略名称', description: '策略描述Markdown'}
        文件名：账号-策略类型-策略名称-YYYYMMDD.md；同账号同类型同名策略重新提交时覆盖旧文件"""
    import re as _re
    import glob as _glob
    payload = request.get_json(silent=True) or {}
    # 策略类型白名单，默认条件选股
    ALLOWED_TYPES = ('条件选股', '以股选股')
    strategy_type = (payload.get('type') or '条件选股').strip()
    if strategy_type not in ALLOWED_TYPES:
        return jsonify({'error': '策略类型不合法，仅支持：条件选股、以股选股'}), 400
    name = (payload.get('name') or '').strip()
    description = payload.get('description') or ''
    if not name:
        return jsonify({'error': '策略名称不能为空'}), 400
    if not description.strip():
        return jsonify({'error': '策略描述不能为空'}), 400

    def _safe(seg, default):
        # 清理文件名片段：只保留中文、字母、数字、下划线、连字符
        seg = _re.sub(r'[^\w一-鿿\-]', '_', seg).strip('_')
        return seg or default

    account = _safe(session.get('account') or '', 'unknown')
    safe_type = _safe(strategy_type, '条件选股')
    safe_name = _safe(name, 'strategy')
    date_str = datetime.now().strftime('%Y%m%d')
    filename = f'{account}-{safe_type}-{safe_name}-{date_str}.md'
    os.makedirs(STRATEGY_DESC_DIR, exist_ok=True)
    # 删除同账号-同类型-同名称的旧文件，实现同名策略覆盖
    old_pattern = os.path.join(STRATEGY_DESC_DIR, f'{account}-{safe_type}-{safe_name}-*.md')
    for old_file in _glob.glob(old_pattern):
        try:
            os.remove(old_file)
        except OSError:
            pass
    filepath = os.path.join(STRATEGY_DESC_DIR, filename)
    with open(filepath, 'w', encoding='utf-8') as f:
        f.write(f'# {name}\n\n'
                f'> 提交账号：{session.get("account") or account}\n'
                f'> 策略类型：{strategy_type}\n'
                f'> 提交日期：{datetime.now().strftime("%Y-%m-%d")}\n\n'
                f'{description}\n')
    return jsonify({'ok': True, 'filename': filename}), 201


def _safe_filename_segment(seg, default):
    """文件名片段清理：只保留中文、字母、数字、下划线、连字符。"""
    seg = re.sub(r'[^\w一-鿿\-]', '_', seg).strip('_')
    return seg or default


def _parse_strategy_filename(account, filename):
    """解析「账号-策略类型-策略名称-YYYYMMDD.md」文件名。

    返回 dict(type, name, date) 或 None（不属于该账号/格式不符）。
    """
    import os as _os
    base = _os.path.basename(filename)
    if not base.endswith('.md'):
        return None
    stem = base[:-3]
    prefix = account + '-'
    if not stem.startswith(prefix):
        return None
    rest = stem[len(prefix):]
    # 末尾固定 -YYYYMMDD
    m = re.match(r'^(.+)-(\d{8})$', rest)
    if not m:
        return None
    middle, date_str = m.group(1), m.group(2)
    # 类型只有两种，按前缀匹配
    stype = None
    for t in ('条件选股', '以股选股'):
        if middle == t or middle.startswith(t + '-'):
            stype = t
            break
    if stype is None:
        return None
    name = middle[len(stype) + 1:] if len(middle) > len(stype) + 1 else ''
    return {'type': stype, 'name': name, 'date': date_str}


@app.route('/api/my_strategies')
def api_my_strategies():
    """功能：列出当前登录账号提交的全部策略（文件名以「账号-」前缀过滤），按日期降序。

    方法：GET
    参数：无
    返回：JSON {strategies, error}"""
    import glob as _glob
    import os as _os
    account = (session.get('account') or '').strip()
    if not account:
        return jsonify({'error': '请先登录'}), 401
    safe_account = _safe_filename_segment(account, '')
    if not safe_account:
        return jsonify({'strategies': []})
    items = []
    for fp in _glob.glob(_os.path.join(STRATEGY_DESC_DIR, safe_account + '-*.md')):
        base = _os.path.basename(fp)
        info = _parse_strategy_filename(safe_account, base)
        if not info:
            continue
        items.append({
            'filename': base,
            'type': info['type'],
            'name': info['name'],
            'date': info['date'],
        })
    items.sort(key=lambda x: (x['date'], x['type'], x['name']), reverse=True)
    return jsonify({'strategies': items})


@app.route('/api/my_strategy')
def api_my_strategy():
    """功能：读取当前账号名下单个策略文件内容（供编辑回填）。

    方法：GET
    参数：query/body 参数 filename
    返回：JSON {filename, type, name, date, description, error}

    参数：query/body 参数 filename
        返回：JSON {filename, type, name, date, description, error}"""
    import os as _os
    account = (session.get('account') or '').strip()
    if not account:
        return jsonify({'error': '请先登录'}), 401
    safe_account = _safe_filename_segment(account, '')
    filename = (request.args.get('filename') or '').strip()
    if not re.fullmatch(r'[\w一-鿿\-]+\.md', filename):
        return jsonify({'error': '文件名不合法'}), 400
    info = _parse_strategy_filename(safe_account, filename)
    if not info:
        return jsonify({'error': '策略不存在或无权访问'}), 404
    filepath = _os.path.join(STRATEGY_DESC_DIR, _os.path.basename(filename))
    if not _os.path.isfile(filepath):
        return jsonify({'error': '策略文件不存在'}), 404
    with open(filepath, encoding='utf-8') as f:
        content = f.read()
    # 剥离自动生成的头部：# 标题 与若干 > 元信息行，保留正文描述
    body = re.sub(r'^#[^\n]*\n+(?:>[^\n]*\n+)*', '', content, count=1).strip()
    return jsonify({
        'filename': filename,
        'type': info['type'],
        'name': info['name'],
        'date': info['date'],
        'description': body,
    })


# ---------------------------------------------------------------------------
# 以股选股（find_*similar*.py）页面与执行接口
# ---------------------------------------------------------------------------

_find_similar_state = {}   # {script: {status, start, end, rc, duration, log, pid, params}}

# 相似选股批次结果表：每次运行存一批，永久保留历史批次与各自的模版股票标记
FIND_SIMILAR_RESULT_DDL = """
    CREATE TABLE IF NOT EXISTS find_similar_result_t (
      batch_no VARCHAR(64) NOT NULL COMMENT '批次号(一次运行)',
      script VARCHAR(120) NOT NULL COMMENT '选股脚本文件名',
      strategy_name VARCHAR(120) NOT NULL COMMENT '策略名称',
      template_code VARCHAR(16) NULL COMMENT '模版股票代码',
      template_name VARCHAR(50) NULL COMMENT '模版股票名称',
      start_date VARCHAR(10) NULL COMMENT '查询开始日期',
      end_date VARCHAR(10) NULL COMMENT '查询结束日期',
      result_date VARCHAR(8) NULL COMMENT '结果交易日',
      threshold VARCHAR(24) NULL COMMENT '相似度阈值',
      ts_code VARCHAR(12) NOT NULL COMMENT '股票代码',
      stock_name VARCHAR(50) NULL COMMENT '股票名称',
      similarity FLOAT NULL COMMENT '相似度(0~1)',
      rank_no INT NULL COMMENT '批次内排名',
      is_template TINYINT NOT NULL DEFAULT 0 COMMENT '是否模版股票本身',
      industry VARCHAR(120) NULL COMMENT '行业分类',
      created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
      PRIMARY KEY (batch_no, ts_code),
      KEY idx_script_created (script, created_at)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""

INSERT_FIND_SIMILAR_RESULT_SQL = """
    INSERT INTO find_similar_result_t
      (batch_no, script, strategy_name, template_code, template_name, start_date,
       end_date, result_date, threshold, ts_code, stock_name, similarity, rank_no,
       is_template, industry)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
"""

_find_similar_table_ready = False


def _ensure_find_similar_result_table():
    """首次使用时建批次结果表（已存在则复用）。"""
    global _find_similar_table_ready
    if not _find_similar_table_ready:
        _find_similar_table_ready = execute_db(FIND_SIMILAR_RESULT_DDL)
    return _find_similar_table_ready


def _find_similar_strategy_title(script):
    """按脚本文件名取策略中文名（取不到时退回文件名）。"""
    for m in _load_strategies_meta():
        if m.get('file') == script:
            return m.get('title') or m.get('strategy') or script
    return script


def _save_find_similar_batch(script, batch_no, params, template_code, template_name,
                             result_date, stocks):
    """把一次相似选股结果按批次落库；同批次重复保存先清空再写（幂等）。"""
    if not batch_no or not stocks or not _ensure_find_similar_result_table():
        return False
    execute_db('DELETE FROM find_similar_result_t WHERE batch_no = %s', (batch_no,))
    title = _find_similar_strategy_title(script)
    threshold = params.get('min_similarity') or params.get('min_score') \
        or params.get('threshold') or ''
    start_date = (params.get('start') or '').strip().replace('-', '') or None
    end_date = (params.get('end') or '').strip().replace('-', '') or None
    ok = True
    for idx, r in enumerate(stocks, 1):
        ok = execute_db(INSERT_FIND_SIMILAR_RESULT_SQL, (
            batch_no, script, title, template_code, template_name,
            start_date, end_date, result_date, str(threshold),
            r.get('ts_code'), r.get('stock_name'), r.get('score'),
            idx, 1 if r.get('is_template') else 0, (r.get('industry') or '')[:120] or None,
        )) and ok
    return ok


@app.route('/find_similar')
def find_similar_page():
    """功能：以股选股页面：参数输入 + 模板/相似股票 K 线展示。

    方法：GET
    参数：query/body 参数 script
    返回：HTML 页面 pages/以股选股.html"""
    script = request.args.get('script', '').strip()
    return send_from_directory(PAGE_DIR, '以股选股.html')


@app.route('/api/find_similar_run', methods=['POST'])
def api_find_similar_run():
    """功能：后台执行 find_*similar*.py 脚本，返回启动结果。

    方法：POST
    参数：query/body 参数 script、args
    返回：JSON {state, error}

    请求体：{script: 'find_ma5_shape_similar.py', args: {target: '301171.SZ', ...}}"""
    payload = request.get_json(silent=True) or {}
    script = (payload.get('script') or '').strip()
    # 以股选股脚本白名单：find_*similar*.py
    if not re.fullmatch(r'find_[A-Za-z0-9_]*similar[A-Za-z0-9_]*\.py', script):
        return jsonify({'error': '脚本名不合法'}), 400
    script_path = os.path.join(BASE_DIR, script)
    if not os.path.isfile(script_path):
        return jsonify({'error': '脚本不存在'}), 400
    if script in RETIRED_STRATEGY_FILES:
        return jsonify({'error': '该策略已下线，无法运行'}), 400

    with _manual_lock:
        current = _find_similar_state.get(script)
        if current and current.get('status') == 'running':
            return jsonify({'error': '正在执行中，请等待完成', 'state': dict(current)}), 409

        # 构造命令行参数
        args_map = payload.get('args') or {}
        cmd_args = []
        # find_ma5_shape_similar.py：模板代码为位置参数，另需 --start/--end
        if script == 'find_ma5_shape_similar.py':
            target = (args_map.get('target') or args_map.get('code') or '').strip()
            if not target:
                return jsonify({'error': '缺少模板股票代码 target/code 参数'}), 400
            start = (args_map.get('start') or '').strip()
            end = (args_map.get('end') or '').strip()
            if not start or not end:
                return jsonify({'error': '缺少开始日期 start 或结束日期 end 参数'}), 400
            cmd_args.append(target)
            cmd_args.extend(['--start', start, '--end', end])
        # find_DTW_similar.py：股票为位置参数，另接 --min-similarity
        elif script == 'find_DTW_similar.py':
            stock = (args_map.get('stock') or args_map.get('target')
                     or args_map.get('code') or '').strip()
            if not stock:
                return jsonify({'error': '缺少模板股票名称或代码 stock 参数'}), 400
            start = (args_map.get('start') or '').strip()
            end = (args_map.get('end') or '').strip()
            if not start or not end:
                return jsonify({'error': '缺少开始日期 start 或结束日期 end 参数'}), 400
            cmd_args.extend([stock, start, end])
            min_similarity = args_map.get('min_similarity')
            if min_similarity not in (None, ''):
                cmd_args.extend(['--min-similarity', str(min_similarity)])
        else:
            return jsonify({'error': '暂不支持的相似选股脚本: %s' % script}), 400

        # 通用可选参数
        min_score = args_map.get('min_score')
        if min_score:
            cmd_args.extend(['--min-score', str(min_score)])
        top = args_map.get('top')
        if top:
            cmd_args.extend(['--top', str(top)])
        window = args_map.get('window')
        if window:
            cmd_args.extend(['--window', str(window)])

        # 全局并发名额：已满时直接拒绝，避免连点把机器打满
        if not _acquire_child_slot():
            return jsonify({'error': '系统并发任务已达上限（%d 个），请稍后再试'
                                     % _MAX_RUNNING_CHILDREN}), 429

        try:
            os.makedirs(MANUAL_LOG_DIR, exist_ok=True)
            started = datetime.now()
            run_id = 'strategy_%s_%s' % (started.strftime('%Y%m%d_%H%M%S'),
                                         script[:-3])
            log_name = 'manual_%s_%s.log' % (script[:-3], started.strftime('%Y%m%d_%H%M%S'))
            log_fp = open(os.path.join(MANUAL_LOG_DIR, log_name), 'a', encoding='utf-8')
            try:
                proc = subprocess.Popen([sys.executable, script_path] + cmd_args,
                                        cwd=BASE_DIR,
                                        stdout=log_fp, stderr=subprocess.STDOUT)
            except OSError as e:
                log_fp.close()
                _release_child_slot()
                return jsonify({'error': f'启动失败: {e}'}), 500
        except Exception:
            _release_child_slot()
            raise

        # biz_date 取模板结束日（代表选股目标日），无则 None
        biz_date = (args_map.get('end') or args_map.get('target') or '').strip() or None
        state = {'status': 'running', 'start': started.strftime('%Y-%m-%d %H:%M:%S'),
                 'end': None, 'rc': None, 'duration': None,
                 'log': log_name, 'pid': proc.pid,
                 'run_id': run_id, 'biz_date': biz_date,
                 'params': args_map}
        _find_similar_state[script] = state

    # 写入 task_run_log_t running 状态（与条件选股共用 source='strategy'）
    try:
        write_manual_run_log(script, 'running', state['start'], None, None,
                             log=log_name, source='strategy',
                             biz_date=biz_date, run_id=run_id)
    except Exception:
        pass

    # 后台收割进程
    def _reap_find_similar(script, proc, started, log_fp, run_id, biz_date):
        try:
            proc.wait()
            ended = datetime.now()
            rc = proc.returncode
            duration = round((ended - started).total_seconds(), 1)
            end_str = ended.strftime('%Y-%m-%d %H:%M:%S')
            log_fp.close()
            with _manual_lock:
                s = _find_similar_state.get(script)
                if s:
                    s.update(status='success' if rc == 0 else 'failed',
                             end=end_str, rc=rc, duration=duration)
            # 回写 task_run_log_t 最终状态（同一 run_id → UPSERT 更新）
            try:
                write_manual_run_log(script, 'success' if rc == 0 else 'failed',
                                     s.get('start') if s else started.strftime('%Y-%m-%d %H:%M:%S'),
                                     end_str, duration,
                                     rc=rc, log=log_name, source='strategy',
                                     biz_date=biz_date, run_id=run_id)
            except Exception:
                pass
        finally:
            _release_child_slot()

    threading.Thread(target=_reap_find_similar,
                     args=(script, proc, started, log_fp, run_id, biz_date),
                     daemon=True).start()
    return jsonify({'state': {k: v for k, v in state.items() if k != 'proc'}}), 202


@app.route('/api/find_similar_status')
def api_find_similar_status():
    """功能：查询以股选股脚本执行状态。

    方法：GET
    参数：query/body 参数 script
    返回：JSON {statuses}"""
    script = request.args.get('script', '').strip()
    if not script:
        return jsonify({'statuses': {}})
    with _manual_lock:
        s = _find_similar_state.get(script)
    return jsonify({'statuses': {script: dict(s) if s else None}})


@app.route('/api/find_similar_results')
def api_find_similar_results():
    """功能：从日志中解析以股选股执行结果（相似股票列表）。

    方法：GET
    参数：query/body 参数 script
    返回：JSON {template_code, template_name, result_date, stocks, error}

    解析日志中 "🔥 相似度排名前N：" 之后的股票列表行。"""
    script = request.args.get('script', '').strip()
    with _manual_lock:
        s = _find_similar_state.get(script)
    if not s or s.get('status') != 'success':
        return jsonify({'error': '脚本未成功执行'}), 400

    log_path = os.path.join(MANUAL_LOG_DIR, s.get('log') or '')
    stocks = []
    template_code = None
    try:
        with open(log_path, encoding='utf-8', errors='replace') as f:
            lines = f.readlines()
    except OSError:
        return jsonify({'error': '日志文件不存在'}), 500

    # 从参数中提取模板股票代码（余弦策略允许填名称，故优先用日志中解析出的代码）
    params = s.get('params') or {}
    if params.get('target'):
        template_code = params['target'].upper().strip()
    elif params.get('code'):
        template_code = params['code'].upper().strip()
    for line in lines:
        if '目标股票' in line or '目标标的' in line:
            m = re.search(r'([0-9A-Za-z]{5,6}\.(?:SH|SZ|BJ))', line, re.I)
            if m:
                template_code = m.group(1).upper()
                break

    # 解析计算结果日期（结果列表的交易日）：
    # - 旧 ma5/wave2 日志为"目标日期[: ]YYYYMMDD"
    # - find_ma5_shape_similar 新日志为"日期区间: YYYYMMDD ~ YYYYMMDD"，取结束日
    # - price_vol 取"候选扫描区间"终点日
    result_date = None
    for line in lines:
        m = re.search(r'目标日期[:：]?\s*(\d{8})', line)
        if m:
            result_date = m.group(1)
            break
    if not result_date:
        for line in lines:
            if '日期区间' in line or '扫描区间' in line:
                m = re.search(r'(\d{4}-?\d{2}-?\d{2})\s*~\s*(\d{4}-?\d{2}-?\d{2})', line)
                if m:
                    result_date = m.group(2).replace('-', '')
                break

    # 解析 "🔥 相似度排名" 后的股票列表
    # 行格式：" 1. 301171.SZ 最终=0.9..." / " 1. 688213.SH 思特威 行业=半导体 相似度=1.0000"
    in_results = False
    stock_rows = []
    for line in lines:
        stripped = line.strip()
        if '相似度排名' in stripped:
            in_results = True
            continue
        if not in_results:
            continue
        m = re.match(r'\d+\.\s+([A-Za-z0-9.]+)', stripped)
        if m:
            code = m.group(1)
            score_m = re.search(r'(?:相似度|综合|得分|最终)=([0-9.]+)', stripped)
            ind_m = re.search(r'行业=(\S+)', stripped)
            stocks.append(code)
            stock_rows.append({
                'ts_code': code,
                'score': float(score_m.group(1)) if score_m else None,
                'industry': ind_m.group(1) if ind_m else None,
            })
        elif stripped and not stripped.startswith('=') and not stripped.startswith('🎉'):
            break  # 结果列表结束

    # 补充股票名称/行业
    if stocks:
        placeholders = ','.join(['%s'] * len(stocks))
        rows = query_db(f"""
            SELECT ts_code, stock_name, industry FROM stock_info_t
            WHERE ts_code IN ({placeholders})
        """, tuple(stocks))
        name_map = {r['ts_code']: r['stock_name'] for r in rows} if rows else {}
        industry_map = {r['ts_code']: r.get('industry') for r in rows} if rows else {}
    else:
        name_map, industry_map = {}, {}

    # 模板股票名称
    template_name = None
    if template_code:
        rows = query_db("SELECT stock_name FROM stock_info_t WHERE ts_code = %s",
                        (template_code,))
        if rows:
            template_name = rows[0]['stock_name']

    result_list = [{
        'ts_code': r['ts_code'],
        'stock_name': name_map.get(r['ts_code']),
        # 相似度/行业：余弦策略日志中直接给出，其余策略回退到 stock_info_t
        'score': r['score'],
        'industry': r['industry'] or industry_map.get(r['ts_code']),
        'is_template': bool(template_code and r['ts_code'] == template_code),
    } for r in stock_rows]
    # 按批次落库：保留每次选股结果与各自的模版股票标记（入库失败不影响本次返回）
    batch_no = (s or {}).get('run_id') or ''
    _save_find_similar_batch(script, batch_no, params, template_code, template_name,
                             result_date, result_list)

    return jsonify({
        'template_code': template_code,
        'template_name': template_name,
        'result_date': result_date,
        'batch_no': batch_no,
        'stocks': result_list,
    })


@app.route('/api/find_similar_batches')
def api_find_similar_batches():
    """功能：返回某相似选股脚本的历史批次列表（每次运行一批，含各自的模版股票）。

    方法：GET
    参数：query/body 参数 script、limit（默认 50）
    返回：JSON {batches: [{batch_no, strategy_name, template_code, template_name,
                          start_date, end_date, result_date, threshold,
                          stock_count, created_at}], error}"""
    script = request.args.get('script', '').strip()
    if not script:
        return jsonify({'batches': []})
    if not _ensure_find_similar_result_table():
        return jsonify({'batches': [], 'error': '结果表不可用'}), 500
    try:
        limit = max(1, min(int(request.args.get('limit') or 50), 200))
    except ValueError:
        limit = 50
    rows = query_db("""
        SELECT batch_no,
               MAX(strategy_name) AS strategy_name,
               MAX(template_code) AS template_code,
               MAX(template_name) AS template_name,
               MAX(start_date) AS start_date,
               MAX(end_date) AS end_date,
               MAX(result_date) AS result_date,
               MAX(threshold) AS threshold,
               COUNT(*) AS stock_count,
               MAX(created_at) AS created_at
        FROM find_similar_result_t
        WHERE script = %s
        GROUP BY batch_no
        ORDER BY created_at DESC
        LIMIT %s
    """, (script, limit))
    batches = []
    for r in rows or []:
        if r.get('created_at') is not None:
            r['created_at'] = str(r['created_at'])
        batches.append(r)
    return jsonify({'batches': batches})


@app.route('/api/find_similar_batch')
def api_find_similar_batch():
    """功能：返回指定批次的相似选股明细（股票、相似度、是否模版股票本身）。

    方法：GET
    参数：query/body 参数 batch_no
    返回：JSON {batch, rows, error}"""
    batch_no = request.args.get('batch_no', '').strip()
    if not batch_no:
        return jsonify({'error': '缺少 batch_no 参数'}), 400
    rows = query_db("""
        SELECT ts_code, stock_name, similarity, rank_no, is_template, industry,
               strategy_name, template_code, template_name, result_date,
               start_date, end_date, threshold, created_at
        FROM find_similar_result_t
        WHERE batch_no = %s
        ORDER BY rank_no, ts_code
    """, (batch_no,))
    if rows is None:
        return jsonify({'error': '数据库连接失败'}), 500
    if not rows:
        return jsonify({'error': '批次不存在'}), 404
    head = rows[0]
    batch = {k: head.get(k) for k in ('strategy_name', 'template_code', 'template_name',
                                      'result_date', 'start_date', 'end_date', 'threshold')}
    batch['batch_no'] = batch_no
    batch['stock_count'] = len(rows)
    batch['created_at'] = str(head.get('created_at') or '')
    for r in rows:
        r['created_at'] = str(r.get('created_at') or '')
    return jsonify({'batch': batch, 'rows': rows})


@app.route('/api/kline_range')
def api_kline_range():
    """功能：返回指定股票在指定日期范围内的日K数据。

    方法：GET
    参数：query/body 参数 code、start、end
    返回：JSON {ts_code, stock_name, klines, vols, amounts, marks, basic, error}"""
    code = request.args.get('code', '').strip()
    start = request.args.get('start', '').strip()
    end = request.args.get('end', '').strip()
    if not code:
        return jsonify({'error': '缺少 code 参数'}), 400

    sql = """SELECT d.trade_date, d.open, d.high, d.low, d.close, d.vol, d.amount, d.pct_chg,
                    b.circ_mv
             FROM stock_daily_t d
             LEFT JOIN stock_daily_basic_info_t b
                    ON b.ts_code = d.ts_code AND b.trade_date = d.trade_date
             WHERE d.ts_code = %s"""
    params = [code]
    if start:
        sql += " AND d.trade_date >= %s"
        params.append(start)
    if end:
        sql += " AND d.trade_date <= %s"
        params.append(end)
    sql += " ORDER BY d.trade_date"
    rows = query_db(sql, tuple(params))
    if rows is None:
        return jsonify({'error': '数据库连接失败'}), 500
    if not rows:
        return jsonify({'error': f'未找到 {code} 的行情数据'}), 404

    klines, vols, amounts = [], [], []
    for r in rows:
        klines.append({
            'date': _fmt_date(r['trade_date']),
            'ohlc': [r['open'], r['close'], r['low'], r['high']],
            'vol': r['vol'],
            'amount': r['amount'],
            'pct_chg': r['pct_chg'],
            'circ_mv': r['circ_mv'],   # 当日流通市值（万元），用于换手率
        })
        vols.append(r['vol'])
        amounts.append(r['amount'])   # 千元

    # 查股票名称
    name_rows = query_db("SELECT stock_name FROM stock_info_t WHERE ts_code = %s", (code,))
    stock_name = name_rows[0]['stock_name'] if name_rows else None

    # 最新总市值/TTM PE（stock_daily_basic_info_t，总市值单位为万元）
    basic_rows = query_db("""
        SELECT trade_date, total_mv, circ_mv, pe_ttm
        FROM stock_daily_basic_info_t
        WHERE ts_code = %s
        ORDER BY trade_date DESC LIMIT 1
    """, (code,))
    basic = None
    if basic_rows:
        b = basic_rows[0]
        basic = {
            'trade_date': _fmt_date(b['trade_date']),
            'total_mv_yi': round(b['total_mv'] / 10000, 2) if b['total_mv'] is not None else None,
            'circ_mv_yi': round(b['circ_mv'] / 10000, 2) if b['circ_mv'] is not None else None,
            'pe_ttm': b['pe_ttm'],
        }

    return jsonify({
        'ts_code': code,
        'stock_name': stock_name,
        'klines': klines,
        'vols': vols,
        'amounts': amounts,
        'marks': [],          # 区间视图不叠加策略命中标记
        'basic': basic,
    })


# ---------- 股票监控预警（K线页面规则 + 监控管理页面） ----------

MONITOR_RULE_TYPES = {
    'break_resistance': '放量突破压力位预警',
    'break_support': '放量跌破支撑位预警',
    'volume_surge': '放量大阳预警',
    'pct_change': '涨跌幅异动预警',
    'price_break': '放量突破固定价格预警',
    'shrink_to_support': '股价缩量到达支撑位预警',
    'near_resistance': '股价接近压力位预警',
    'ma5_slope_gt': 'MA5斜率角度预警',
}

_MONITOR_CODE_RE = re.compile(r'^\d{6}(\.(SH|SZ|BJ|CSI))?$', re.IGNORECASE)


def _monitor_pos_number(raw, key, label, integer=False):
    """从规则参数中取正数；非法时抛 ValueError（供接口返回 400）。"""
    try:
        v = float((raw or {}).get(key))
    except (TypeError, ValueError):
        raise ValueError(f'请填写{label}')
    if not math.isfinite(v) or v <= 0:
        raise ValueError(f'{label}需为大于0的数字')
    return int(v) if integer else round(v, 2)


def _monitor_build_rule(rule_type, raw_params):
    """校验规则参数并生成 (规范化参数, 规则内容文本)。"""
    if rule_type not in MONITOR_RULE_TYPES:
        raise ValueError('规则类型不合法')
    raw_params = raw_params if isinstance(raw_params, dict) else {}
    if rule_type in ('break_resistance', 'break_support'):
        n = _monitor_pos_number(raw_params, 'n', '成交量统计天数', integer=True)
        m = _monitor_pos_number(raw_params, 'm', '成交量放大倍数')
        pct = _monitor_pos_number(raw_params, 'pct', '涨跌幅条件')
        name = '压力位' if rule_type == 'break_resistance' else '支撑位'
        verb = '突破' if rule_type == 'break_resistance' else '跌破'
        pct_word = '涨幅' if rule_type == 'break_resistance' else '跌幅'
        content = f'放量{verb}{name}：成交量≥前{n}日均量的{m:g}倍 或 {pct_word}超{pct:g}%'
        return {'n': n, 'm': m, 'pct': pct}, content
    if rule_type == 'volume_surge':
        n = _monitor_pos_number(raw_params, 'n', '成交额统计天数', integer=True)
        m = _monitor_pos_number(raw_params, 'm', '成交额放大倍数')
        pct = _monitor_pos_number(raw_params, 'pct', '涨幅条件')
        content = f'放量大阳：成交额>前{n}日均额的{m:g}倍 且 涨幅>{pct:g}%'
        return {'n': n, 'm': m, 'pct': pct}, content
    if rule_type == 'pct_change':
        up = _monitor_pos_number(raw_params, 'up', '上涨幅度')
        down = _monitor_pos_number(raw_params, 'down', '下跌幅度')
        return {'up': up, 'down': down}, f'涨跌幅异动：涨超{up:g}%或跌超{down:g}%'
    if rule_type == 'shrink_to_support':
        n = _monitor_pos_number(raw_params, 'n', '成交量统计天数', integer=True)
        m = _monitor_pos_number(raw_params, 'm', '成交量缩小倍数')
        pct = _monitor_pos_number(raw_params, 'pct', '支撑位距离')
        content = (f'缩量到达支撑位：收盘价<支撑位×(1+{pct:g}%) '
                   f'且成交量<前{n}日均量的{m:g}倍')
        return {'n': n, 'm': m, 'pct': pct}, content
    if rule_type == 'ma5_slope_gt':
        days = _monitor_pos_number(raw_params, 'days', '均线统计天数', integer=True)
        deg = _monitor_pos_number(raw_params, 'deg', '斜率角度')
        content = f'MA5斜率角度：近{days}个交易日MA5斜率>{deg:g}°'
        return {'days': days, 'deg': deg}, content
    if rule_type == 'near_resistance':
        pct = _monitor_pos_number(raw_params, 'pct', '距压力位幅度')
        return {'pct': pct}, f'股价接近压力位：收盘价距压力位不超过{pct:g}%'
    price = _monitor_pos_number(raw_params, 'price', '触发价格')
    pct = _monitor_pos_number(raw_params, 'pct', '涨幅条件')
    return {'price': price, 'pct': pct}, f'放量突破固定价格：价格超{price:g}且涨幅超{pct:g}%'


def _monitor_norm_dates(data):
    """校验规则有效期，返回 ('YYYY-MM-DD', 'YYYY-MM-DD')；非法抛 ValueError。"""
    def parse(key, label):
        s = (data.get(key) or '').strip()
        try:
            return datetime.strptime(s, '%Y-%m-%d').date()
        except (TypeError, ValueError):
            raise ValueError(f'请填写{label}')
    start = parse('start_date', '有效期开始日期')
    end = parse('end_date', '有效期结束日期')
    if end < start:
        raise ValueError('有效期结束日期不能早于开始日期')
    return start.strftime('%Y-%m-%d'), end.strftime('%Y-%m-%d')


def _monitor_norm_code(raw):
    """校验代码并补全后缀，返回 stock_daily_t/index_daily_t 中的 ts_code 或 None。

    支持个股（.SH/.SZ/.BJ）与指数（如中证全指 000985.CSI）。
    """
    code = (raw or '').strip().upper()
    if not _MONITOR_CODE_RE.match(code):
        return None
    return _resolve_sr_ts_code(code)


def _monitor_rule_row(row):
    """数据库规则行 → 前端 JSON。"""
    params = {}
    try:
        params = json.loads(row.get('rule_params') or '{}')
    except (TypeError, ValueError):
        params = {}
    return {
        'id': row['id'],
        'ts_code': row['ts_code'],
        'stock_name': row['stock_name'],
        'rule_type': row['rule_type'],
        'rule_type_name': MONITOR_RULE_TYPES.get(row['rule_type'], row['rule_type']),
        'rule_content': row['rule_content'],
        'rule_params': params,
        'start_date': row['start_date'].strftime('%Y-%m-%d') if row.get('start_date') else '',
        'end_date': row['end_date'].strftime('%Y-%m-%d') if row.get('end_date') else '',
        'is_valid': bool(row.get('is_valid')),
        'created_by': row.get('created_by'),
        'create_time': row['create_time'].strftime('%Y-%m-%d %H:%M:%S') if row.get('create_time') else '',
    }


@app.route('/monitor')
def monitor_page():
    """功能：监控管理页：监控信息（预警日志）+ 规则配置（规则查询、编辑与删除）。

    方法：GET
    参数：无
    返回：HTML 页面 pages/股票监控.html"""
    return send_from_directory(PAGE_DIR, '股票监控.html')


@app.route('/api/monitor/rules', methods=['GET'])
def api_monitor_rules():
    """功能：返回监控规则列表（按当前登录账号隔离）；可选 ts_code 过滤。is_valid 表示当前日期是否在有效期内。

    方法：GET
    参数：query/body 参数 ts_code
    返回：JSON {ok, rules, error}"""
    account = (session.get('account') or '').strip()
    code = (request.args.get('ts_code') or '').strip().upper()
    sql = """
        SELECT id, ts_code, stock_name, rule_type, rule_content, rule_params,
               start_date, end_date, created_by, create_time,
               (CURDATE() BETWEEN start_date AND end_date) AS is_valid
        FROM stock_monitor_rule_t
        WHERE created_by = %s
    """
    params = [account]
    if code:
        sql += " AND ts_code = %s"
        params.append(code)
    sql += " ORDER BY id DESC"
    rows = query_db(sql, tuple(params))
    if rows is None:
        return jsonify({'ok': False, 'error': '数据库连接失败'}), 500
    return jsonify({'ok': True, 'rules': [_monitor_rule_row(r) for r in rows]})


@app.route('/api/monitor/rules', methods=['POST'])
def api_monitor_rule_create():
    """功能：新增监控规则：规则内容必填（规则类型+参数）、有效期必填。

    方法：POST
    参数：query/body 参数 ts_code、code、rule_type、rule_params、params、stock_name
    返回：JSON {ok, error, id, rule_content, stock_name}"""
    data = request.get_json(silent=True) or {}
    ts_code = _monitor_norm_code(data.get('ts_code') or data.get('code'))
    if not ts_code:
        return jsonify({'ok': False, 'error': '股票代码不合法或不存在行情数据'}), 400
    rule_type = (data.get('rule_type') or '').strip()
    try:
        params, content = _monitor_build_rule(rule_type, data.get('rule_params') or data.get('params'))
        start_date, end_date = _monitor_norm_dates(data)
    except ValueError as e:
        return jsonify({'ok': False, 'error': str(e)}), 400

    stock_name = (data.get('stock_name') or '').strip()
    if not stock_name:
        name_rows = query_db("SELECT stock_name FROM stock_info_t WHERE ts_code = %s", (ts_code,))
        stock_name = (name_rows[0]['stock_name'] if name_rows else '') or ts_code.split('.')[0]

    conn = get_mysql_connection()
    if not conn:
        return jsonify({'ok': False, 'error': '数据库连接失败'}), 500
    try:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO stock_monitor_rule_t
                    (ts_code, stock_name, rule_type, rule_content, rule_params,
                     start_date, end_date, created_by)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """, (ts_code, stock_name, rule_type, content,
                  json.dumps(params, ensure_ascii=False, separators=(',', ':')),
                  start_date, end_date, session.get('account')))
            conn.commit()
            return jsonify({'ok': True, 'id': cur.lastrowid,
                            'rule_content': content,
                            'stock_name': stock_name})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        close_connection(conn)


@app.route('/api/monitor/rules/<int:rule_id>', methods=['PUT'])
def api_monitor_rule_update(rule_id):
    """功能：修改监控规则（规则类型/参数/有效期）。

    方法：PUT
    参数：query/body 参数 rule_type、rule_params、params、start_date、end_date
    返回：JSON {ok, rule_content, error}"""
    data = request.get_json(silent=True) or {}
    account = (session.get('account') or '').strip()
    rows = query_db("SELECT id, rule_type, rule_params, start_date, end_date "
                    "FROM stock_monitor_rule_t WHERE id = %s AND created_by = %s",
                    (rule_id, account))
    if rows is None:
        return jsonify({'ok': False, 'error': '数据库连接失败'}), 500
    if not rows:
        return jsonify({'ok': False, 'error': '规则不存在'}), 404
    old = rows[0]
    rule_type = (data.get('rule_type') or old['rule_type']).strip()
    raw_params = data.get('rule_params') or data.get('params')
    if not isinstance(raw_params, dict):
        try:
            raw_params = json.loads(old.get('rule_params') or '{}')
        except (TypeError, ValueError):
            raw_params = {}
    try:
        params, content = _monitor_build_rule(rule_type, raw_params)
        start_date, end_date = _monitor_norm_dates({
            'start_date': data.get('start_date') or (old['start_date'].strftime('%Y-%m-%d') if old.get('start_date') else ''),
            'end_date': data.get('end_date') or (old['end_date'].strftime('%Y-%m-%d') if old.get('end_date') else ''),
        })
    except ValueError as e:
        return jsonify({'ok': False, 'error': str(e)}), 400

    conn = get_mysql_connection()
    if not conn:
        return jsonify({'ok': False, 'error': '数据库连接失败'}), 500
    try:
        with conn.cursor() as cur:
            cur.execute("""
                UPDATE stock_monitor_rule_t
                SET rule_type = %s, rule_content = %s, rule_params = %s,
                    start_date = %s, end_date = %s
                WHERE id = %s AND created_by = %s
            """, (rule_type, content,
                  json.dumps(params, ensure_ascii=False, separators=(',', ':')),
                  start_date, end_date, rule_id, account))
            conn.commit()
        return jsonify({'ok': True, 'rule_content': content})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        close_connection(conn)


@app.route('/api/monitor/rules/<int:rule_id>', methods=['DELETE'])
def api_monitor_rule_delete(rule_id):
    """功能：删除监控规则（同时删除该规则的预警日志）。仅允许删除当前账号自己的规则。

    方法：DELETE
    参数：无
    返回：JSON {ok, error}"""
    account = (session.get('account') or '').strip()
    conn = get_mysql_connection()
    if not conn:
        return jsonify({'ok': False, 'error': '数据库连接失败'}), 500
    try:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM stock_monitor_rule_t WHERE id = %s AND created_by = %s",
                        (rule_id, account))
            deleted = cur.rowcount
            cur.execute("DELETE FROM stock_monitor_log_t WHERE rule_id = %s AND account = %s",
                        (rule_id, account))
            conn.commit()
        if not deleted:
            return jsonify({'ok': False, 'error': '规则不存在'}), 404
        return jsonify({'ok': True})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        close_connection(conn)


@app.route('/api/monitor/logs')
def api_monitor_logs():
    """功能：返回有效期内的预警信息列表（stock_monitor_log_t + 规则有效期）。

    方法：GET
    参数：query/body 参数 ts_code
    返回：JSON {ok, logs, error}"""
    account = (session.get('account') or '').strip()
    code = (request.args.get('ts_code') or '').strip().upper()
    sql = """
        SELECT l.id, l.rule_id, l.ts_code, l.stock_name, l.trade_date, l.rule_type,
               l.rule_content, l.trigger_detail, l.create_time,
               r.start_date, r.end_date
        FROM stock_monitor_log_t l
        JOIN stock_monitor_rule_t r ON r.id = l.rule_id
        WHERE CURDATE() BETWEEN r.start_date AND r.end_date
          AND l.account = %s
    """
    params = [account]
    if code:
        sql += " AND l.ts_code = %s"
        params.append(code)
    sql += " ORDER BY l.trade_date DESC, l.id DESC LIMIT 1000"
    rows = query_db(sql, tuple(params))
    if rows is None:
        return jsonify({'ok': False, 'error': '数据库连接失败'}), 500
    items = [{
        'id': r['id'],
        'rule_id': r['rule_id'],
        'ts_code': r['ts_code'],
        'stock_name': r['stock_name'],
        'trade_date': r['trade_date'],
        'trade_date_fmt': _fmt_date(r['trade_date']),
        'rule_type': r['rule_type'],
        'rule_type_name': MONITOR_RULE_TYPES.get(r['rule_type'], r['rule_type']),
        'rule_content': r['rule_content'],
        'trigger_detail': r.get('trigger_detail') or '',
        'start_date': r['start_date'].strftime('%Y-%m-%d') if r.get('start_date') else '',
        'end_date': r['end_date'].strftime('%Y-%m-%d') if r.get('end_date') else '',
        'create_time': r['create_time'].strftime('%Y-%m-%d %H:%M:%S') if r.get('create_time') else '',
    } for r in rows]
    return jsonify({'ok': True, 'logs': items})


@app.route('/api/monitor/today_count')
def api_monitor_today_count():
    """功能：返回当天被触发的监控规则条数（去重规则），用于导航栏红色角标。

    方法：GET
    参数：无
    返回：JSON {ok, count, error}"""
    account = (session.get('account') or '').strip()
    rows = query_db(
        "SELECT COUNT(DISTINCT rule_id) AS n FROM stock_monitor_log_t "
        "WHERE trade_date = DATE_FORMAT(CURDATE(), '%%Y%%m%%d') AND account = %s",
        (account,))
    if rows is None:
        return jsonify({'ok': False, 'error': '数据库连接失败'}), 500
    return jsonify({'ok': True, 'count': int(rows[0].get('n') or 0)})


if __name__ == '__main__':
    # 单实例锁：防止重复启动多个 Flask 进程导致任务重复生成
    _PID_FILE = os.path.join(tempfile.gettempdir(), 'myfirstqt_flask.pid')
    _pid_fd = open(_PID_FILE, 'w')
    try:
        _lock_fd(_pid_fd.fileno())
    except (IOError, OSError):
        _hint = ('netstat -ano | findstr :5000' if os.name == 'nt'
                 else 'lsof -ti:5000 | xargs kill -9')
        sys.exit(f'❌ 已有 Flask 实例在运行（{_PID_FILE} 被占用）。\n'
                 f'   请先执行：{_hint}\n'
                 f'   然后重新启动。')
    _pid_fd.write(str(os.getpid()))
    _pid_fd.flush()
    print(f'🔒 Flask 单实例锁已获取（PID={os.getpid()}, lock={_PID_FILE}）')

    from calc_user_login import init_user_table
    init_user_table()   # 建表并初始化默认账号

    # 启动回收：上次进程退出时中断的回测任务在注册表里仍为 running，
    # 统一标记为失败，避免前端一直显示「运行中」并挡住同参数任务重复提交
    from backtest_backend import fail_orphan_backtest_tasks
    _orphan_n, _orphan_err = fail_orphan_backtest_tasks()
    if _orphan_err:
        print(f'⚠️ 回测任务启动回收失败：{_orphan_err}')
    elif _orphan_n:
        print(f'♻️ 已回收 {_orphan_n} 个上次残留的回测任务（标记为失败）')

    # threaded：智能分析报告需串行调用多个数据源（数十秒），多线程避免阻塞其他页面
    app.run(host=os.environ.get('APP_HOST', '127.0.0.1'),
            port=int(os.environ.get('APP_PORT', '5000')),
            debug=False, threaded=True)

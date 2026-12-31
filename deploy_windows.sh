#!/bin/bash
# ============================================================================
# 力矩量化选股平台 - Windows 一键部署脚本
# 运行环境: Windows 10/11 + Git Bash（右键“以管理员身份运行”后执行）
# 使用方式: 在 Git Bash 中执行  bash deploy_windows.sh
# 可选: PIP_MIRROR=https://pypi.tuna.tsinghua.edu.cn/simple bash deploy_windows.sh
# 可选: BACKFILL_DAYS=0 bash deploy_windows.sh   # 跳过部署时的历史数据回补
# ============================================================================
set -e
trap 'err "部署中断：第 ${LINENO} 行执行失败，请查看上方日志"' ERR

# ---------------------------- 配置区(可按需修改) ----------------------------
APP_NAME="myFirstQT"
INSTALL_DIR="${INSTALL_DIR:-/c/${APP_NAME}}"   # Git Bash 路径，对应 C:\myFirstQT
APP_PORT="${APP_PORT:-5000}"
MYSQL_ROOT_PASSWORD="${MYSQL_ROOT_PASSWORD:-12345678}"
MYSQL_DB_NAME="stock_daily_db"
DAILY_TIME="18:00"                             # 每个工作日执行时间
BACKFILL_DAYS="${BACKFILL_DAYS:-200}"          # 首次部署回补历史天数(<=0 跳过)
PIP_MIRROR="${PIP_MIRROR:-}"
TASK_APP="myFirstQT-app"
TASK_DAILY="myFirstQT-daily"

C_GREEN='\033[0;32m'; C_YELLOW='\033[1;33m'; C_RED='\033[0;31m'; C_BLUE='\033[0;34m'; C_NC='\033[0m'
log()  { echo -e "${C_BLUE}[$(date '+%H:%M:%S')]${C_NC} $*"; }
ok()   { echo -e "${C_GREEN}[OK]${C_NC} $*"; }
warn() { echo -e "${C_YELLOW}[WARN]${C_NC} $*"; }
err()  { echo -e "${C_RED}[ERR]${C_NC} $*" >&2; }

# ---------------------------- Git 远程仓库绑定 ----------------------------
GIT_REMOTE_URL="https://github.com/yhf2010/torqueQT.git"

# 把部署目录绑定到远程仓库：拷贝项目时排除了 .git，这里重新初始化并设置 origin。
# 已有 origin 时改为更新地址；未安装 git 时只告警，不中断部署。
bind_git_remote() {
    local dir="$1"
    if ! command -v git >/dev/null 2>&1; then
        warn "未安装 git，跳过远程仓库绑定（可后续手动 git init && git remote add origin ${GIT_REMOTE_URL}）"
        return 0
    fi
    (
        cd "${dir}" || exit 1
        if [ ! -d .git ]; then
            git init -q
            ok "已初始化 Git 仓库: ${dir}/.git"
        fi
        if git remote get-url origin >/dev/null 2>&1; then
            git remote set-url origin "${GIT_REMOTE_URL}"
        else
            git remote add origin "${GIT_REMOTE_URL}"
        fi
        ok "已绑定远程仓库 origin: ${GIT_REMOTE_URL}"
        log "后续提交: cd ${dir} && git add -A && git commit -m \"更新\" && git push -u origin HEAD"
    ) || warn "远程仓库绑定失败（不影响部署本身）"
}

# ---------------------------- 前置检查 ----------------------------
case "$(uname -s)" in
    MINGW*|MSYS*|CYGWIN*) ;;
    *) err "请在 Windows 的 Git Bash 中运行本脚本（当前系统: $(uname -s)）"; exit 1 ;;
esac

if ! reg query 'HKU\S-1-5-19' >/dev/null 2>&1; then
    err "请以管理员身份运行 Git Bash（开始菜单搜索 Git Bash -> 右键 -> 以管理员身份运行）"
    exit 1
fi

if [[ ! -f "app.py" ]]; then
    err "未在项目根目录发现 app.py, 请在项目根目录运行本脚本"
    exit 1
fi

SCRIPT_DIR_NOW="$(cd "$(dirname "$0")" && pwd)"
WIN_USER="${USERNAME:-$USER}"
LOCAL_APP_DATA="$(cygpath -u "${LOCALAPPDATA:-C:/Users/${WIN_USER}/AppData/Local}" 2>/dev/null || echo "/c/Users/${WIN_USER}/AppData/Local")"
log "项目源目录: ${SCRIPT_DIR_NOW}"
log "目标部署目录: ${INSTALL_DIR}"

# 停止旧的计划任务（幂等）
MSYS_NO_PATHCONV=1 schtasks /End /TN "${TASK_APP}" >/dev/null 2>&1 || true
rm -f "$(cygpath -u "${TEMP:-C:/Windows/Temp}")/myfirstqt_flask.pid" 2>/dev/null || true

# ============================ 1. 检查/安装 Python ============================
echo
log "==================== 步骤 1/8: 检查 Python ===================="
PY_CMD=()
_py_version() {
    "$@" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || echo "0.0"
}
if command -v py >/dev/null 2>&1 && [[ "$(_py_version py -3)" != "0.0" ]]; then
    PY_CMD=(py -3)
elif command -v python >/dev/null 2>&1 && [[ "$(_py_version python)" != "0.0" ]]; then
    PY_CMD=(python)
elif command -v python3 >/dev/null 2>&1 && [[ "$(_py_version python3)" != "0.0" ]]; then
    PY_CMD=(python3)
fi

_PY_VER="0.0"
[[ ${#PY_CMD[@]} -gt 0 ]] && _PY_VER="$(_py_version "${PY_CMD[@]}")"
if [[ "$(printf '%s\n' "${_PY_VER}" "3.8" | sort -V | head -1)" == "3.8" ]]; then
    ok "Python 版本: ${_PY_VER}"
else
    warn "未检测到 Python 3.8+（当前 ${_PY_VER}），尝试通过 winget 安装 Python 3.12 ..."
    if command -v winget >/dev/null 2>&1; then
        MSYS_NO_PATHCONV=1 winget install -e --id Python.Python.3.12 --silent \
            --accept-package-agreements --accept-source-agreements || true
        for p in "${LOCAL_APP_DATA}"/Programs/Python/Python3*/python.exe; do
            [[ -x "$p" ]] && PY_CMD=("$p")
        done
        if [[ ${#PY_CMD[@]} -eq 0 ]] && command -v py >/dev/null 2>&1; then
            PY_CMD=(py -3)
        fi
        _PY_VER="0.0"
        [[ ${#PY_CMD[@]} -gt 0 ]] && _PY_VER="$(_py_version "${PY_CMD[@]}")"
    fi
fi

if [[ "$(printf '%s\n' "${_PY_VER}" "3.8" | sort -V | head -1)" != "3.8" ]]; then
    err "Python 3.8+ 未安装成功。请手动安装 Python 3.10+（勾选 Add python.exe to PATH）后重试"
    err "下载地址: https://www.python.org/downloads/windows/"
    exit 1
fi
ok "Python 就绪: ${_PY_VER}"

# ============================ 2. 检查 MySQL ============================
echo
log "==================== 步骤 2/8: 检查 MySQL ===================="
find_mysql() {
    local d
    if command -v mysql >/dev/null 2>&1; then
        MYSQL_BIN="$(command -v mysql)"
        return 0
    fi
    for d in "/c/Program Files/MySQL/MySQL Server 8.0/bin" \
             "/c/Program Files/MySQL/MySQL Server 8.4/bin" \
             "/c/Program Files/MySQL/MySQL Server 9.0/bin" \
             "/c/Program Files/MariaDB 11.4/bin" \
             "/c/Program Files/MariaDB 10.11/bin"; do
        if [[ -x "${d}/mysql.exe" ]]; then
            MYSQL_BIN="${d}/mysql.exe"
            return 0
        fi
    done
    return 1
}

if ! find_mysql; then
    warn "未找到 mysql.exe，尝试通过 winget 安装 MySQL ..."
    if command -v winget >/dev/null 2>&1; then
        MSYS_NO_PATHCONV=1 winget install -e --id Oracle.MySQL --silent \
            --accept-package-agreements --accept-source-agreements || true
    fi
    if ! find_mysql; then
        err "MySQL 未安装或不在 PATH 中"
        err "请先安装 MySQL Community Server（安装时设置 root 密码为 ${MYSQL_ROOT_PASSWORD}）"
        err "下载地址: https://dev.mysql.com/downloads/installer/"
        exit 1
    fi
fi
MYSQL_DIR="$(dirname "${MYSQL_BIN}")"
MYSQLADMIN="${MYSQL_DIR}/mysqladmin.exe"
[[ -x "${MYSQLADMIN}" ]] || MYSQLADMIN="$(command -v mysqladmin || true)"
ok "MySQL 客户端: ${MYSQL_BIN}"

# 启动 MySQL 服务（Windows 服务名常见为 MySQL80/MySQL84/MySQL）
MYSQL_SVC=""
for svc in MySQL80 MySQL84 MySQL90 MySQL57 MySQL MariaDB; do
    if sc.exe query "${svc}" 2>/dev/null | grep -qi "SERVICE_NAME"; then
        MYSQL_SVC="${svc}"
        net start "${svc}" >/dev/null 2>&1 || true
        break
    fi
done
[[ -n "${MYSQL_SVC}" ]] && ok "MySQL 服务: ${MYSQL_SVC}" || warn "未找到 MySQL 服务，若已用其他方式启动可忽略"

log "等待 MySQL 就绪..."
MYSQL_UP=0
for i in $(seq 1 30); do
    if [[ -n "${MYSQLADMIN}" ]] && { "${MYSQLADMIN}" -uroot --silent >/dev/null 2>&1 || \
       "${MYSQLADMIN}" -uroot -p"${MYSQL_ROOT_PASSWORD}" --silent >/dev/null 2>&1; }; then
        MYSQL_UP=1
        break
    fi
    sleep 1
done
[[ "${MYSQL_UP}" -eq 1 ]] || { err "MySQL 未就绪，请检查服务状态"; exit 1; }
ok "MySQL 已启动"

# root 认证：优先空密码/socket，其次使用配置密码
if "${MYSQL_BIN}" -uroot -e "SELECT 1" >/dev/null 2>&1; then
    "${MYSQL_BIN}" -uroot -e "ALTER USER 'root'@'localhost' IDENTIFIED BY '${MYSQL_ROOT_PASSWORD}'; FLUSH PRIVILEGES;"
    ok "已设置 MySQL root 密码"
elif "${MYSQL_BIN}" -uroot -p"${MYSQL_ROOT_PASSWORD}" -e "SELECT 1" >/dev/null 2>&1; then
    warn "MySQL root 密码已存在, 跳过设置"
else
    err "无法登录 MySQL root。请确认安装时设置的 root 密码与脚本 MYSQL_ROOT_PASSWORD 一致"
    exit 1
fi
MYSQL_CMD=("${MYSQL_BIN}" -uroot -p"${MYSQL_ROOT_PASSWORD}")

"${MYSQL_CMD[@]}" -e "CREATE DATABASE IF NOT EXISTS \`${MYSQL_DB_NAME}\` DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"
ok "数据库 ${MYSQL_DB_NAME} 就绪"

# ============================ 3. 拷贝项目文件 ============================
echo
log "==================== 步骤 3/8: 拷贝项目文件 ===================="
mkdir -p "${INSTALL_DIR}"
if [[ "$(cd "${SCRIPT_DIR_NOW}" && pwd -P)" != "$(cd "${INSTALL_DIR}" 2>/dev/null && pwd -P)" ]]; then
    tar -C "${SCRIPT_DIR_NOW}" \
        --exclude=.venv --exclude=venv --exclude=.git \
        --exclude=__pycache__ --exclude='*.pyc' \
        --exclude=cron_logs --exclude=manual_logs --exclude=backfill_logs --exclude=logs \
        --exclude=outputs --exclude=reports --exclude=uploads \
        --exclude='*.log' \
        -cf - . | tar -C "${INSTALL_DIR}" -xf -
    ok "项目文件已拷贝到 ${INSTALL_DIR}"
else
    warn "源目录即部署目录, 跳过拷贝"
fi
mkdir -p "${INSTALL_DIR}/cron_logs" "${INSTALL_DIR}/manual_logs" "${INSTALL_DIR}/logs" "${INSTALL_DIR}/backfill_logs"
# 绑定远程 Git 仓库（.git 不在拷贝范围内，需在部署目录重新初始化）
bind_git_remote "${INSTALL_DIR}"

# ============================ 4. 创建虚拟环境并安装依赖 ============================
echo
log "==================== 步骤 4/8: 安装 Python 依赖 ===================="
cd "${INSTALL_DIR}"
VENV_PY="${INSTALL_DIR}/.venv/Scripts/python.exe"
if [[ ! -x "${VENV_PY}" ]]; then
    rm -rf "${INSTALL_DIR}/.venv"
    "${PY_CMD[@]}" -m venv .venv
    ok "虚拟环境创建于 ${INSTALL_DIR}/.venv"
else
    warn ".venv 已存在, 跳过创建"
fi

PIP_ARGS=()
[[ -n "${PIP_MIRROR}" ]] && PIP_ARGS=(-i "${PIP_MIRROR}")
"${VENV_PY}" -m pip install --upgrade pip --quiet "${PIP_ARGS[@]}"
if ! "${VENV_PY}" -m pip install -r requirements.txt --no-input "${PIP_ARGS[@]}"; then
    warn "完整依赖安装失败，尝试跳过 OCR 依赖后继续"
    grep -vi '^rapidocr' requirements.txt > /tmp/requirements_core.txt
    "${VENV_PY}" -m pip install -r /tmp/requirements_core.txt --no-input "${PIP_ARGS[@]}"
    "${VENV_PY}" -m pip install rapidocr-onnxruntime --no-input "${PIP_ARGS[@]}" \
        || warn "OCR 依赖安装失败：截图识别功能不可用，其余功能正常"
    rm -f /tmp/requirements_core.txt
fi

"${VENV_PY}" -c "import flask, pymysql, cryptography, pandas, numpy, requests, tushare, akshare, matplotlib" \
    || { err "关键 Python 依赖校验失败"; exit 1; }
"${VENV_PY}" -c "import rapidocr_onnxruntime" >/dev/null 2>&1 \
    || warn "未安装 OCR 依赖，智能分析截图识别功能不可用"
ok "Python 依赖安装完成"

# ============================ 5. 同步表结构并初始化数据 ============================
echo
log "==================== 步骤 5/8: 同步表结构与初始化数据 ===================="
DDL_FILE="${INSTALL_DIR}/init_stock_daily_db/stock_daily_db_ddl.sql"
[[ -f "${DDL_FILE}" ]] || { err "DDL 文件不存在: ${DDL_FILE}"; exit 1; }
DDL_WIN="$(cygpath -w "${DDL_FILE}")"

log "同步表结构（缺表建表、缺列补列）..."
"${VENV_PY}" - "${MYSQL_DB_NAME}" "${DDL_WIN}" "${MYSQL_ROOT_PASSWORD}" <<'PYEOF'
import re
import sys

import pymysql

db, ddl_path, pwd = sys.argv[1], sys.argv[2], sys.argv[3]
text = open(ddl_path, encoding='utf-8').read()
blocks = re.findall(r'CREATE TABLE (?:IF NOT EXISTS )?`([^`]+)` \((.*?)\n\) ENGINE=([^;]*);', text, re.S)
if not blocks:
    print('[schema] 未能从 DDL 解析到建表语句')
    sys.exit(1)

conn = pymysql.connect(host='127.0.0.1', port=3306, user='root', password=pwd,
                       database=db, charset='utf8mb4', autocommit=True)
created = added = 0
seeds = []
try:
    with conn.cursor() as cur:
        for table, body, tail in blocks:
            cur.execute("SELECT 1 FROM information_schema.tables "
                        "WHERE table_schema=%s AND table_name=%s", (db, table))
            if not cur.fetchone():
                cur.execute("CREATE TABLE `%s` (%s\n) ENGINE=%s" % (table, body, tail))
                created += 1
                continue
            cur.execute("SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema=%s AND table_name=%s", (db, table))
            have = {r[0].lower() for r in cur.fetchall()}
            for line in body.splitlines():
                m = re.match(r'  `([^`]+)`\s+(.*)$', line)
                if not m:
                    continue
                col, definition = m.group(1), m.group(2).strip().rstrip(',')
                if col.lower() in have:
                    continue
                cur.execute("ALTER TABLE `%s` ADD COLUMN `%s` %s" % (table, col, definition))
                added += 1
        # 执行 DDL 中的种子数据（INSERT IGNORE），保持 DDL 为表结构与初始数据的唯一来源
        seeds = re.findall(r'INSERT IGNORE INTO `[^`]+`[^;]*;', text)
        for stmt in seeds:
            cur.execute(stmt)
finally:
    conn.close()
print('[schema] 解析 %d 张表：新建 %d 张，补字段 %d 个，执行种子 %d 条'
      % (len(blocks), created, added, len(seeds)))
PYEOF
ok "数据表结构同步完成"

log "初始化登录用户（默认 luckboy/luckboy123）..."
DEFAULT_PWD_HASH="$(printf 'luckboy123' | sha256sum | awk '{print $1}')"
"${MYSQL_CMD[@]}" "${MYSQL_DB_NAME}" <<EOF
CREATE TABLE IF NOT EXISTS \`user_login_t\` (
  \`id\` int NOT NULL AUTO_INCREMENT COMMENT '主键ID',
  \`account\` varchar(50) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '账号',
  \`password\` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '密码(SHA256)',
  \`login_status\` tinyint NOT NULL DEFAULT 0 COMMENT '登录状态: 0=离线 1=在线',
  \`login_time\` datetime DEFAULT NULL COMMENT '最近登录时间',
  \`logout_time\` datetime DEFAULT NULL COMMENT '最近登出时间',
  \`valid_from_date\` date DEFAULT NULL COMMENT '账号有效期开始日期',
  \`create_time\` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  \`update_time\` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  UNIQUE KEY \`uk_account\` (\`account\`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='用户登录信息表';
INSERT IGNORE INTO \`user_login_t\` (\`account\`, \`password\`, \`valid_from_date\`)
VALUES ('luckboy', '${DEFAULT_PWD_HASH}', CURDATE());
EOF
ok "登录用户初始化完成"

log "初始化股票基础数据 stock_info_t（tushare stock_basic）..."
TS_TOKEN="228556619d635e28811329f4ecf6c70ae9ab57cc7a4e4d9b3b540ff3"
"${VENV_PY}" - "${MYSQL_ROOT_PASSWORD}" "${MYSQL_DB_NAME}" "${TS_TOKEN}" <<'PYEOF'
import re
import sys

pwd, db, token = sys.argv[1], sys.argv[2], sys.argv[3]
try:
    import pymysql
    import tushare as ts
    pro = ts.pro_api(token)
    df = pro.stock_basic(exchange='', list_status='L',
                         fields='ts_code,symbol,name,area,industry,market,list_date,exchange')
    if df is None or df.empty:
        print("tushare stock_basic 返回为空，跳过初始化")
        sys.exit(0)
    rows = []
    for _, r in df.iterrows():
        code = str(r.get('ts_code') or '')
        if not re.match(r'^\d{6}\.(SH|SZ|BJ)$', code):
            continue
        rows.append((code, str(r['name'] or '').strip(), r.get('industry'), r.get('area'),
                     str(r.get('list_date') or ''), r.get('market'), r.get('exchange')))
    conn = pymysql.connect(host='127.0.0.1', port=3306, user='root', password=pwd,
                           database=db, charset='utf8mb4')
    try:
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT IGNORE INTO stock_info_t "
                "(ts_code, stock_name, industry, area, list_date, market, exchange) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s)", rows)
            cur.executemany(
                "UPDATE stock_info_t SET stock_name=%s, industry=%s, area=%s, list_date=%s, "
                "market=%s, exchange=%s WHERE ts_code=%s",
                [(x[1], x[2], x[3], x[4], x[5], x[6], x[0]) for x in rows])
        conn.commit()
        print(f"股票基础数据初始化完成: {len(rows)} 条")
    finally:
        conn.close()
except Exception as e:
    print(f"股票基础数据初始化跳过（可后续手动执行 update_stock_info_daily.py）: {e}")
    sys.exit(0)
PYEOF
ok "数据初始化完成"

# ============================ 6. 回补历史数据 ============================
echo
log "==================== 步骤 6/8: 回补最近 ${BACKFILL_DAYS} 天历史数据 ===================="
# 通过 backfill_history_data.py 按依赖顺序调用各 update_xx.py；失败不阻断部署
if ! [[ "${BACKFILL_DAYS}" =~ ^[0-9]+$ ]]; then
    warn "BACKFILL_DAYS=${BACKFILL_DAYS} 不是有效数字，跳过历史数据回补"
elif [[ "${BACKFILL_DAYS}" -le 0 ]]; then
    warn "BACKFILL_DAYS=${BACKFILL_DAYS}，跳过历史数据回补"
else
    log "开始回补（耗时较长，日志见 ${INSTALL_DIR}/backfill_logs）..."
    if PYTHONIOENCODING=utf-8 "${VENV_PY}" "${INSTALL_DIR}/backfill_history_data.py" \
        --days "${BACKFILL_DAYS}"; then
        ok "历史数据回补完成（日志: ${INSTALL_DIR}/backfill_logs）"
    else
        warn "历史数据回补存在失败步骤，不阻断部署；可稍后手动重跑："
        warn "  PYTHONIOENCODING=utf-8 ${VENV_PY} ${INSTALL_DIR}/backfill_history_data.py --days ${BACKFILL_DAYS}"
    fi
fi

# ============================ 7. 配置定时任务 ============================
echo
log "==================== 步骤 7/8: 配置每日定时任务 ===================="
CRON_PY="${INSTALL_DIR}/run_daily_stock_tasks.py"
[[ -f "${CRON_PY}" ]] || { err "定时任务脚本不存在: ${CRON_PY}"; exit 1; }
ok "定时任务脚本: ${CRON_PY}"

INSTALL_WIN="$(cygpath -w "${INSTALL_DIR}")"
DAILY_BAT="${INSTALL_DIR}/run_daily_stock_tasks.bat"
{
    printf '@echo off\r\n'
    printf 'cd /d "%s"\r\n' "${INSTALL_WIN}"
    printf 'set PYTHONIOENCODING=utf-8\r\n'
    printf 'set PYTHONUTF8=1\r\n'
    printf '"%%~dp0.venv\\Scripts\\python.exe" run_daily_stock_tasks.py\r\n'
} > "${DAILY_BAT}"

MSYS_NO_PATHCONV=1 schtasks /Create /F /TN "${TASK_DAILY}" /SC WEEKLY \
    /D MON,TUE,WED,THU,FRI /ST "${DAILY_TIME}" /RU "SYSTEM" /RL HIGHEST \
    /TR "$(cygpath -w "${DAILY_BAT}")" >/dev/null
ok "每日任务已创建: 周一至周五 ${DAILY_TIME}"

# ============================ 8. 启动应用并配置开机自启 ============================
echo
log "==================== 步骤 8/8: 启动应用 ===================="
APP_BAT="${INSTALL_DIR}/start_app.bat"
{
    printf '@echo off\r\n'
    printf 'cd /d "%s"\r\n' "${INSTALL_WIN}"
    printf 'set PYTHONIOENCODING=utf-8\r\n'
    printf 'set PYTHONUTF8=1\r\n'
    printf ':loop\r\n'
    printf '"%%~dp0.venv\\Scripts\\python.exe" app.py >> "%%~dp0logs\\app.log" 2>&1\r\n'
    printf 'timeout /t 5 /nobreak >nul\r\n'
    printf 'goto loop\r\n'
} > "${APP_BAT}"

MSYS_NO_PATHCONV=1 schtasks /Create /F /TN "${TASK_APP}" /SC ONSTART /RU "SYSTEM" /RL HIGHEST \
    /TR "$(cygpath -w "${APP_BAT}")" >/dev/null
MSYS_NO_PATHCONV=1 schtasks /Run /TN "${TASK_APP}" >/dev/null 2>&1 || true

log "等待应用启动..."
APP_OK=0
for i in $(seq 1 30); do
    if curl.exe -fsS -o /dev/null "http://127.0.0.1:${APP_PORT}/login" 2>/dev/null; then
        APP_OK=1
        break
    fi
    sleep 1
done
if [[ "${APP_OK}" -eq 1 ]]; then
    ok "应用已启动: http://127.0.0.1:${APP_PORT}/login"
else
    err "应用启动失败，请查看日志: ${INSTALL_DIR}\\logs\\app.log"
    tail -30 "${INSTALL_DIR}/logs/app.log" 2>/dev/null || true
    exit 1
fi

# 防火墙放行端口
MSYS_NO_PATHCONV=1 netsh advfirewall firewall delete rule name="${APP_NAME} ${APP_PORT}" >/dev/null 2>&1 || true
MSYS_NO_PATHCONV=1 netsh advfirewall firewall add rule name="${APP_NAME} ${APP_PORT}" \
    dir=in action=allow protocol=TCP localport="${APP_PORT}" >/dev/null 2>&1 || \
    warn "防火墙规则添加失败，如无法访问请手动放行 TCP ${APP_PORT}"

# ============================ 部署完成总结 ============================
echo
echo -e "${C_GREEN}==================== 部署完成 ====================${C_NC}"
echo
echo "项目目录:      ${INSTALL_WIN}"
echo "Python 虚拟环境: ${INSTALL_WIN}\\.venv"
echo "数据库:        ${MYSQL_DB_NAME} (root/${MYSQL_ROOT_PASSWORD})"
echo "Web 访问:      http://127.0.0.1:${APP_PORT}  或  http://<本机IP>:${APP_PORT}"
echo "开机自启:      计划任务 ${TASK_APP}（开机后自动启动 app.py）"
echo "每日任务:      计划任务 ${TASK_DAILY}（周一至周五 ${DAILY_TIME}）"
echo
echo -e "${C_YELLOW}常用命令（Git Bash）:${C_NC}"
echo "  启动应用:      MSYS_NO_PATHCONV=1 schtasks /Run /TN ${TASK_APP}"
echo "  停止应用:      MSYS_NO_PATHCONV=1 schtasks /End /TN ${TASK_APP}"
echo "  查看日志:      tail -f ${INSTALL_DIR}/logs/app.log"
echo "  手动跑定时任务: \"%CD%\\.venv\\Scripts\\python.exe\" run_daily_stock_tasks.py"
echo "  回补历史数据:    PYTHONIOENCODING=utf-8 ${INSTALL_DIR}/.venv/Scripts/python.exe ${INSTALL_DIR}/backfill_history_data.py --days 300"
echo
echo -e "${C_YELLOW}注意事项:${C_NC}"
echo "  1. 登录账号: luckboy / luckboy123"
echo "  2. MySQL root 密码需与脚本配置一致（默认 ${MYSQL_ROOT_PASSWORD}）"
echo "  3. 首次运行定时任务需联网拉取 tushare/akshare 数据"
echo "  4. 重复执行本脚本不会清空已有数据（缺表建表、缺列补列）"
echo "  5. 步骤 6 会用 backfill_history_data.py 回补最近 ${BACKFILL_DAYS} 天数据（较耗时）；"
echo "     BACKFILL_DAYS=0 bash deploy_windows.sh 可跳过"

#!/bin/bash
# ============================================================================
# 力矩量化选股平台 - macOS 一键部署脚本
# 适配系统: macOS 11+（Intel / Apple Silicon 均可）
# 运行方式: 在项目根目录直接执行（无需 sudo，Homebrew 需要时会在内部提示密码）
#   bash deploy_mac.sh
# 可选:
#   PIP_MIRROR=https://pypi.tuna.tsinghua.edu.cn/simple bash deploy_mac.sh
#   BACKFILL_DAYS=0 bash deploy_mac.sh        # 跳过部署时的历史数据回补
#   INSTALL_DIR=$HOME/quant bash deploy_mac.sh # 自定义部署目录
#   DAILY_TIME=18:00 bash deploy_mac.sh        # 例行任务每日执行时间
# ============================================================================
set -e
trap 'err "部署中断：第 ${LINENO} 行执行失败，请查看上方日志"' ERR

# ---------------------------- 配置区(可按需修改) ----------------------------
APP_NAME="myFirstQT"
INSTALL_DIR="${INSTALL_DIR:-$HOME/${APP_NAME}}"      # 部署目录
APP_HOST="${APP_HOST:-127.0.0.1}"                    # app.py 监听地址
APP_PORT="${APP_PORT:-5000}"                         # app.py 监听端口
MYSQL_ROOT_PASSWORD="${MYSQL_ROOT_PASSWORD:-12345678}"
MYSQL_DB_NAME="stock_daily_db"
DAILY_TIME="${DAILY_TIME:-18:00}"                    # 每周一至周五执行时间
BACKFILL_DAYS="${BACKFILL_DAYS:-200}"                # 首次部署回补历史天数(<=0 跳过)
PIP_MIRROR="${PIP_MIRROR:-}"

# launchd 标识（务必与 module_cron_schedule.py 中 MACOS_PLIST 保持一致）
PLIST_DIR="$HOME/Library/LaunchAgents"
DAILY_LABEL="com.luckboy.dailystocktasks"
DAILY_PLIST="${PLIST_DIR}/${DAILY_LABEL}.plist"
APP_LABEL="com.luckboy.myfirstqt.app"
APP_PLIST="${PLIST_DIR}/${APP_LABEL}.plist"

UID_NUM="$(id -u)"

C_GREEN='\033[0;32m'; C_YELLOW='\033[1;33m'; C_RED='\033[0;31m'; C_BLUE='\033[0;34m'; C_NC='\033[0m'
log()  { echo -e "${C_BLUE}[$(date '+%H:%M:%S')]${C_NC} $*"; }
ok()   { echo -e "${C_GREEN}[OK]${C_NC} $*"; }
warn() { echo -e "${C_YELLOW}[WARN]${C_NC} $*"; }
err()  { echo -e "${C_RED}[ERR]${C_NC} $*" >&2; }

py_ok() { "$1" -c 'import sys; raise SystemExit(0 if sys.version_info[:2] >= (3, 8) else 1)' >/dev/null 2>&1; }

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
if [[ "$(uname -s)" != "Darwin" ]]; then
    err "本脚本仅适用于 macOS（当前系统: $(uname -s)）"
    exit 1
fi
if [[ "${UID_NUM}" -eq 0 ]]; then
    err "请不要用 sudo 运行：Homebrew 与 launchd 需要以登录用户身份执行"
    exit 1
fi
if [[ ! -f "app.py" ]]; then
    err "未在项目根目录发现 app.py, 请在项目根目录运行本脚本"
    exit 1
fi

SCRIPT_DIR_NOW="$(cd "$(dirname "$0")" && pwd)"
log "项目源目录: ${SCRIPT_DIR_NOW}"
log "目标部署目录: ${INSTALL_DIR}"

# ============================ 1. 检查环境依赖 ============================
echo
log "==================== 步骤 1/8: 检查环境依赖 ===================="

# Homebrew（macOS 包管理标准入口，用于安装 Python / MySQL）
ensure_brew() {
    if command -v brew >/dev/null 2>&1; then return 0; fi
    local b
    for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do
        if [[ -x "$b" ]]; then eval "$("$b" shellenv)"; return 0; fi
    done
    warn "未检测到 Homebrew，尝试自动安装（需联网，过程中可能要求输入登录密码）..."
    NONINTERACTIVE=1 /bin/bash -c \
        "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)" || return 1
    for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do
        if [[ -x "$b" ]]; then eval "$("$b" shellenv)"; return 0; fi
    done
    return 1
}
if ! ensure_brew; then
    err "Homebrew 安装失败。请手动安装后重试：https://brew.sh"
    exit 1
fi
ok "Homebrew: $(brew --version | head -1)"

# Python 3.8+
PYTHON_BIN="$(command -v python3 || true)"
if [[ -z "${PYTHON_BIN}" ]] || ! py_ok "${PYTHON_BIN}"; then
    warn "未检测到 Python 3.8+，使用 Homebrew 安装 python ..."
    brew install python || true
    PYTHON_BIN="$(brew --prefix)/bin/python3"
    if [[ ! -x "${PYTHON_BIN}" ]] || ! py_ok "${PYTHON_BIN}"; then
        local_prefix="$(brew --prefix python 2>/dev/null || true)"
        for cand in "${local_prefix}/bin/"python3.[0-9]*; do
            if [[ -x "$cand" && "$cand" != *-config ]] && py_ok "$cand"; then
                PYTHON_BIN="$cand"; break
            fi
        done
    fi
fi
if [[ -z "${PYTHON_BIN}" ]] || ! py_ok "${PYTHON_BIN}"; then
    err "Python 3.8+ 未就绪。请执行：brew install python"
    exit 1
fi
ok "Python: ${PYTHON_BIN} ($("${PYTHON_BIN}" -c 'import platform;print(platform.python_version())'))"

# MySQL 客户端
find_mysql() {
    local p
    for p in "$(command -v mysql 2>/dev/null)" \
             /opt/homebrew/bin/mysql /usr/local/bin/mysql \
             /opt/homebrew/opt/mysql/bin/mysql /usr/local/opt/mysql/bin/mysql \
             /usr/local/mysql/bin/mysql; do
        if [[ -n "$p" && -x "$p" ]]; then MYSQL_BIN="$p"; return 0; fi
    done
    return 1
}
if ! find_mysql; then
    warn "未找到 mysql，使用 Homebrew 安装 MySQL ..."
    brew install mysql || true
    find_mysql || { err "MySQL 安装失败，请执行：brew install mysql"; exit 1; }
fi
MYSQL_DIR="$(dirname "${MYSQL_BIN}")"
MYSQLADMIN="${MYSQL_DIR}/mysqladmin"
[[ -x "${MYSQLADMIN}" ]] || MYSQLADMIN="$(command -v mysqladmin || true)"
ok "MySQL 客户端: ${MYSQL_BIN}"

# 时区提示（A股脚本按本地日期判断交易日）
if [[ "$(readlink /etc/localtime 2>/dev/null)" != *"/Asia/Shanghai" ]]; then
    warn "当前系统时区可能不是 Asia/Shanghai；如需调整：sudo systemsetup -settimezone Asia/Shanghai"
fi

# ============================ 2. 拷贝项目文件 ============================
echo
log "==================== 步骤 2/8: 拷贝项目文件 ===================="
mkdir -p "${INSTALL_DIR}"
if [[ "$(cd "${SCRIPT_DIR_NOW}" && pwd -P)" != "$(cd "${INSTALL_DIR}" 2>/dev/null && pwd -P)" ]]; then
    log "拷贝 ${SCRIPT_DIR_NOW} -> ${INSTALL_DIR} ..."
    tar -C "${SCRIPT_DIR_NOW}" \
        --exclude=.venv --exclude=venv --exclude=.git \
        --exclude=__pycache__ --exclude='*.pyc' \
        --exclude=cron_logs --exclude=manual_logs --exclude=backfill_logs --exclude=logs \
        --exclude=outputs --exclude=reports --exclude=uploads \
        --exclude=.screenshots --exclude='*.log' \
        -cf - . | tar -C "${INSTALL_DIR}" -xf -
    ok "项目文件已拷贝到 ${INSTALL_DIR}"
else
    warn "源目录即部署目录, 跳过拷贝"
fi
mkdir -p "${INSTALL_DIR}/cron_logs" "${INSTALL_DIR}/manual_logs" \
         "${INSTALL_DIR}/logs" "${INSTALL_DIR}/backfill_logs"
chmod +x "${INSTALL_DIR}/run_daily_stock_tasks.sh" 2>/dev/null || true
# 绑定远程 Git 仓库（.git 不在拷贝范围内，需在部署目录重新初始化）
bind_git_remote "${INSTALL_DIR}"

# ============================ 3. 创建虚拟环境并安装依赖 ============================
echo
log "==================== 步骤 3/8: 安装 Python 依赖 ===================="
cd "${INSTALL_DIR}"
VENV_PY="${INSTALL_DIR}/.venv/bin/python3"
if [[ ! -x "${VENV_PY}" ]]; then
    rm -rf "${INSTALL_DIR}/.venv"
    "${PYTHON_BIN}" -m venv .venv
    ok "虚拟环境创建于 ${INSTALL_DIR}/.venv"
else
    warn ".venv 已存在, 跳过创建"
fi
VENV_PY="${INSTALL_DIR}/.venv/bin/python3"
if [[ ! -x "${VENV_PY}" ]]; then
    err "虚拟环境创建失败：未找到 ${VENV_PY}"
    exit 1
fi

PIP_ARGS=()
[[ -n "${PIP_MIRROR}" ]] && PIP_ARGS=(-i "${PIP_MIRROR}")
"${VENV_PY}" -m pip install --upgrade pip --quiet "${PIP_ARGS[@]}"

if ! "${VENV_PY}" -m pip install -r requirements.txt --no-input "${PIP_ARGS[@]}"; then
    warn "完整依赖安装失败，尝试跳过 OCR 依赖后继续（OCR 为可选能力）"
    CORE_REQ="$(mktemp)"
    grep -vi '^rapidocr' requirements.txt > "${CORE_REQ}"
    "${VENV_PY}" -m pip install -r "${CORE_REQ}" --no-input "${PIP_ARGS[@]}"
    "${VENV_PY}" -m pip install rapidocr-onnxruntime --no-input "${PIP_ARGS[@]}" \
        || warn "OCR 依赖安装失败：智能分析页的截图识别功能不可用，其余功能正常"
    rm -f "${CORE_REQ}"
fi

if ! PYTHONIOENCODING=utf-8 "${VENV_PY}" -c \
    "import flask, pymysql, cryptography, pandas, numpy, requests, tushare, akshare, matplotlib; print('  ✅ 关键依赖全部可用')"; then
    err "关键 Python 依赖校验失败，请检查上方 pip 安装日志"
    exit 1
fi
PYTHONIOENCODING=utf-8 "${VENV_PY}" -c "import rapidocr_onnxruntime" >/dev/null 2>&1 \
    || warn "未安装 OCR 依赖，智能分析截图识别功能不可用"
ok "Python 依赖安装完成"

# ============================ 4. 启动 MySQL 并配置账号 ============================
echo
log "==================== 步骤 4/8: 配置 MySQL ===================="
if brew services start mysql >/dev/null 2>&1; then
    ok "MySQL 已通过 brew services 启动"
elif [[ -x /usr/local/mysql/support-files/mysql.server ]]; then
    sudo /usr/local/mysql/support-files/mysql.server start >/dev/null 2>&1 || true
    warn "已尝试通过 mysql.server 启动"
else
    warn "未能自动启动 MySQL，请确认已安装并运行：brew services start mysql"
fi

log "等待 MySQL 就绪..."
MYSQL_UP=0
for _ in $(seq 1 30); do
    if [[ -n "${MYSQLADMIN}" ]] && { "${MYSQLADMIN}" -uroot --silent >/dev/null 2>&1 || \
       "${MYSQLADMIN}" -uroot -p"${MYSQL_ROOT_PASSWORD}" --silent >/dev/null 2>&1; }; then
        MYSQL_UP=1; break
    fi
    sleep 1
done
[[ "${MYSQL_UP}" -eq 1 ]] || { err "MySQL 未就绪，请检查：brew services list"; exit 1; }
ok "MySQL 已启动"

# root 认证：优先空密码，其次使用配置密码
if "${MYSQL_BIN}" -uroot -e "SELECT 1" >/dev/null 2>&1; then
    "${MYSQL_BIN}" -uroot -e \
        "ALTER USER 'root'@'localhost' IDENTIFIED BY '${MYSQL_ROOT_PASSWORD}'; FLUSH PRIVILEGES;"
    ok "已设置 MySQL root 密码"
elif "${MYSQL_BIN}" -uroot -p"${MYSQL_ROOT_PASSWORD}" -e "SELECT 1" >/dev/null 2>&1; then
    warn "MySQL root 密码已存在, 跳过设置"
else
    err "无法登录 MySQL root。请确认 root 密码与 MYSQL_ROOT_PASSWORD 一致"
    exit 1
fi
MYSQL_CMD=("${MYSQL_BIN}" -uroot -p"${MYSQL_ROOT_PASSWORD}")

"${MYSQL_CMD[@]}" -e \
    "CREATE DATABASE IF NOT EXISTS \`${MYSQL_DB_NAME}\` DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"
ok "数据库 ${MYSQL_DB_NAME} 就绪"

# ============================ 5. 同步表结构并初始化数据 ============================
echo
log "==================== 步骤 5/8: 同步表结构与初始化数据 ===================="
DDL_FILE="${INSTALL_DIR}/init_stock_daily_db/stock_daily_db_ddl.sql"
[[ -f "${DDL_FILE}" ]] || { err "DDL 文件不存在: ${DDL_FILE}"; exit 1; }

log "同步表结构（缺表建表、缺列补列）..."
PYTHONIOENCODING=utf-8 "${VENV_PY}" - "${MYSQL_DB_NAME}" "${DDL_FILE}" "${MYSQL_ROOT_PASSWORD}" <<'PYEOF'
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
DEFAULT_PWD_HASH="$("${VENV_PY}" -c "import hashlib;print(hashlib.sha256(b'luckboy123').hexdigest())")"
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
PYTHONIOENCODING=utf-8 "${VENV_PY}" - "${MYSQL_ROOT_PASSWORD}" "${MYSQL_DB_NAME}" "${TS_TOKEN}" <<'PYEOF'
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
if ! [[ "${BACKFILL_DAYS}" =~ ^[0-9]+$ ]]; then
    warn "BACKFILL_DAYS=${BACKFILL_DAYS} 不是有效数字，跳过历史数据回补"
elif [[ "${BACKFILL_DAYS}" -le 0 ]]; then
    warn "BACKFILL_DAYS=${BACKFILL_DAYS}，跳过历史数据回补"
else
    log "开始回补（耗时较长，日志见 ${INSTALL_DIR}/backfill_logs）..."
    if PYTHONIOENCODING=utf-8 PYTHONUTF8=1 "${VENV_PY}" \
        "${INSTALL_DIR}/backfill_history_data.py" --days "${BACKFILL_DAYS}"; then
        ok "历史数据回补完成（日志: ${INSTALL_DIR}/backfill_logs）"
    else
        warn "历史数据回补存在失败步骤，不阻断部署；可稍后手动重跑："
        warn "  PYTHONIOENCODING=utf-8 ${VENV_PY} ${INSTALL_DIR}/backfill_history_data.py --days ${BACKFILL_DAYS}"
    fi
fi

# ============================ 7. 配置每日定时任务（launchd） ============================
echo
log "==================== 步骤 7/8: 配置每日定时任务（launchd） ===================="
DAILY_HOUR="${DAILY_TIME%%:*}"
DAILY_MINUTE="${DAILY_TIME##*:}"
if ! [[ "${DAILY_HOUR}" =~ ^[0-9]+$ && "${DAILY_MINUTE}" =~ ^[0-9]+$ ]]; then
    err "DAILY_TIME 格式应为 HH:MM（当前: ${DAILY_TIME}）"
    exit 1
fi
mkdir -p "${PLIST_DIR}"

# 周一到周五 = launchd Weekday 1..5
{
    cat <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>${DAILY_LABEL}</string>
    <key>ProgramArguments</key>
    <array>
        <string>/bin/bash</string>
        <string>${INSTALL_DIR}/run_daily_stock_tasks.sh</string>
    </array>
    <!-- 必须经 bash 包装启动：macOS 14 下 launchd 直调解释器会因 TCC 拒绝访问
         ~/Documents 而无法读取 .venv/pyvenv.cfg，进程直接退出码 1（授 FDA 亦无效）。 -->
    <key>WorkingDirectory</key>
    <string>${INSTALL_DIR}</string>
    <key>StartCalendarInterval</key>
    <array>
PLIST
    for wd in 1 2 3 4 5; do
        cat <<PLIST
        <dict>
            <key>Weekday</key><integer>${wd}</integer>
            <key>Hour</key><integer>${DAILY_HOUR}</integer>
            <key>Minute</key><integer>${DAILY_MINUTE}</integer>
        </dict>
PLIST
    done
    cat <<PLIST
    </array>
    <key>EnvironmentVariables</key>
    <dict>
        <key>PYTHONIOENCODING</key><string>utf-8</string>
        <key>PYTHONUTF8</key><string>1</string>
        <key>TZ</key><string>Asia/Shanghai</string>
        <key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    </dict>
    <key>StandardOutPath</key>
    <string>${INSTALL_DIR}/logs/cron_main.log</string>
    <key>StandardErrorPath</key>
    <string>${INSTALL_DIR}/logs/cron_main.log</string>
</dict>
</plist>
PLIST
} > "${DAILY_PLIST}"

launchctl bootout "gui/${UID_NUM}" "${DAILY_PLIST}" >/dev/null 2>&1 || true
launchctl unload "${DAILY_PLIST}" >/dev/null 2>&1 || true
if launchctl bootstrap "gui/${UID_NUM}" "${DAILY_PLIST}" >/dev/null 2>&1; then
    launchctl enable "gui/${UID_NUM}/${DAILY_LABEL}" >/dev/null 2>&1 || true
    ok "每日任务已创建: 周一至周五 ${DAILY_TIME}（${DAILY_LABEL}）"
elif launchctl load -w "${DAILY_PLIST}" >/dev/null 2>&1; then
    ok "每日任务已创建（legacy load）: 周一至周五 ${DAILY_TIME}"
else
    err "launchd 定时任务加载失败: ${DAILY_PLIST}"
    exit 1
fi

# ============================ 8. 启动应用并配置开机自启（launchd） ============================
echo
log "==================== 步骤 8/8: 启动应用（launchd 开机自启） ===================="
{
    cat <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>${APP_LABEL}</string>
    <key>ProgramArguments</key>
    <array>
        <string>${VENV_PY}</string>
        <string>${INSTALL_DIR}/app.py</string>
    </array>
    <key>WorkingDirectory</key>
    <string>${INSTALL_DIR}</string>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>ThrottleInterval</key>
    <integer>10</integer>
    <key>EnvironmentVariables</key>
    <dict>
        <key>APP_HOST</key><string>${APP_HOST}</string>
        <key>APP_PORT</key><string>${APP_PORT}</string>
        <key>PYTHONUNBUFFERED</key><string>1</string>
        <key>PYTHONIOENCODING</key><string>utf-8</string>
        <key>PYTHONUTF8</key><string>1</string>
        <key>TZ</key><string>Asia/Shanghai</string>
        <key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    </dict>
    <key>StandardOutPath</key>
    <string>${INSTALL_DIR}/logs/app.log</string>
    <key>StandardErrorPath</key>
    <string>${INSTALL_DIR}/logs/app.log</string>
</dict>
</plist>
PLIST
} > "${APP_PLIST}"

launchctl bootout "gui/${UID_NUM}" "${APP_PLIST}" >/dev/null 2>&1 || true
launchctl unload "${APP_PLIST}" >/dev/null 2>&1 || true
if launchctl bootstrap "gui/${UID_NUM}" "${APP_PLIST}" >/dev/null 2>&1; then
    launchctl enable "gui/${UID_NUM}/${APP_LABEL}" >/dev/null 2>&1 || true
    launchctl kickstart -k "gui/${UID_NUM}/${APP_LABEL}" >/dev/null 2>&1 || true
else
    launchctl load -w "${APP_PLIST}" >/dev/null 2>&1 || true
fi

# 健康检查：轮询 /login，最多等待 30 秒
log "等待 app.py 启动..."
APP_OK=0
for _ in $(seq 1 30); do
    if curl -fsS -o /dev/null "http://127.0.0.1:${APP_PORT}/login" 2>/dev/null; then
        APP_OK=1; break
    fi
    sleep 1
done
if [[ "${APP_OK}" -eq 1 ]]; then
    ok "应用已启动: http://127.0.0.1:${APP_PORT}/login"
else
    err "应用启动失败，请查看日志: ${INSTALL_DIR}/logs/app.log"
    tail -30 "${INSTALL_DIR}/logs/app.log" 2>/dev/null || true
    exit 1
fi

# ============================ 部署完成总结 ============================
echo
echo -e "${C_GREEN}==================== 部署完成 ====================${C_NC}"
echo
echo "项目目录:      ${INSTALL_DIR}"
echo "Python 虚拟环境: ${INSTALL_DIR}/.venv"
echo "数据库:        ${MYSQL_DB_NAME} (root/${MYSQL_ROOT_PASSWORD})"
echo "Web 访问:      http://127.0.0.1:${APP_PORT}"
echo "应用自启:      launchd ${APP_LABEL}（登录后常驻，异常自动重启）"
echo "每日任务:      launchd ${DAILY_LABEL}（周一至周五 ${DAILY_TIME}）"
echo
echo -e "${C_YELLOW}常用命令:${C_NC}"
echo "  查看任务列表:  launchctl list | grep com.luckboy"
echo "  启动应用:      launchctl kickstart -k gui/${UID_NUM}/${APP_LABEL}"
echo "  停止应用:      launchctl bootout gui/${UID_NUM} ${APP_PLIST}"
echo "  查看应用日志:  tail -f ${INSTALL_DIR}/logs/app.log"
echo "  手动跑例行任务: ${INSTALL_DIR}/.venv/bin/python3 ${INSTALL_DIR}/run_daily_stock_tasks.py"
echo "  立即触发定时任务: launchctl kickstart -k gui/${UID_NUM}/${DAILY_LABEL}"
echo "  回补历史数据:  PYTHONIOENCODING=utf-8 ${VENV_PY} ${INSTALL_DIR}/backfill_history_data.py --days 300"
echo
echo -e "${C_YELLOW}注意事项:${C_NC}"
echo "  1. 登录账号: luckboy / luckboy123（部署脚本已初始化 user_login_t）"
echo "  2. MySQL root 密码需与脚本配置一致（默认 ${MYSQL_ROOT_PASSWORD}）"
echo "  3. 首次运行定时任务需联网拉取 tushare/akshare 数据"
echo "  4. 重复执行本脚本不会清空已有数据（缺表建表、缺列补列）"
echo "  5. 步骤 6 会用 backfill_history_data.py 回补最近 ${BACKFILL_DAYS} 天数据（较耗时）；"
echo "     BACKFILL_DAYS=0 bash deploy_mac.sh 可跳过"
echo "  6. 定时时间可在「任务与数据监控」页修改（写回 ${DAILY_PLIST}）"
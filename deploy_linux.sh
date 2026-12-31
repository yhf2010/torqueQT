#!/bin/bash
# ============================================================================
# 力矩量化选股平台 - Linux 一键部署脚本
# 适配系统: Ubuntu 20.04+ / Debian 11+ (systemd + apt)
# Python 要求: >= 3.8（Ubuntu 20.04 自带 3.8，Debian 11 自带 3.9 即可）
# 使用方式: sudo bash deploy_linux.sh
# 可选: PIP_MIRROR=https://pypi.tuna.tsinghua.edu.cn/simple sudo -E bash deploy_linux.sh
# 可选: BACKFILL_DAYS=0 sudo -E bash deploy_linux.sh   # 跳过部署时的历史数据回补
# ============================================================================
set -e
trap 'err "部署中断：第 ${LINENO} 行执行失败，请查看上方日志"' ERR

# ---------------------------- 配置区(可按需修改) ----------------------------
APP_NAME="myFirstQT"
APP_USER="myfirstqt"                       # 运行应用的系统用户(自动创建)
INSTALL_DIR="/opt/${APP_NAME}"             # 项目部署目录
MYSQL_ROOT_PASSWORD="12345678"             # MySQL root 密码(需与 module_mysql_connection.py 一致)
MYSQL_DB_NAME="stock_daily_db"             # 数据库名(需与 module_mysql_connection.py 一致)
APP_HOST="0.0.0.0"                         # app.py 监听地址(0.0.0.0 对外可访问)
APP_PORT=5000                               # app.py 监听端口
CRON_SCHEDULE="0 17 * * 1-5"               # 每周一到周五 17:00 执行例行任务
BACKFILL_DAYS="${BACKFILL_DAYS:-300}"      # 首次部署回补历史天数(<=0 跳过)
PYTHON_BIN="python3"
PIP_MIRROR="${PIP_MIRROR:-}"               # 可选 pip 镜像源，如 https://pypi.tuna.tsinghua.edu.cn/simple
SERVICE_NAME="myfirstqt-app.service"
SERVICE_FILE="/etc/systemd/system/${SERVICE_NAME}"

# 颜色输出
C_GREEN='\033[0;32m'; C_YELLOW='\033[1;33m'; C_RED='\033[0;31m'; C_BLUE='\033[0;34m'; C_NC='\033[0m'
log()  { echo -e "${C_BLUE}[$(date '+%H:%M:%S')]${C_NC} $*"; }
ok()   { echo -e "${C_GREEN}[OK]${C_NC} $*"; }
warn() { echo -e "${C_YELLOW}[WARN]${C_NC} $*"; }
err()  { echo -e "${C_RED}[ERR]${C_NC} $*" >&2; }

# ---------------------------- Git 远程仓库绑定 ----------------------------
GIT_REMOTE_URL="https://github.com/yhf2010/torqueQT.git"

# 把部署目录绑定到远程仓库：rsync 排除了 .git，这里重新初始化并设置 origin。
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
if [[ $EUID -ne 0 ]]; then
    err "本脚本需要 root 权限运行, 请使用: sudo bash $0"
    exit 1
fi

if [[ ! -f "app.py" ]]; then
    err "未在项目根目录发现 app.py, 请在项目根目录运行本脚本"
    exit 1
fi

if ! command -v systemctl >/dev/null 2>&1; then
    err "未检测到 systemd, 本脚本适用于标准 Linux 服务器；容器环境请手动部署"
    exit 1
fi

SCRIPT_DIR_NOW="$(cd "$(dirname "$0")" && pwd)"
log "项目源目录: ${SCRIPT_DIR_NOW}"
log "目标部署目录: ${INSTALL_DIR}"

# 幂等：先停止旧服务，避免拷贝文件时进程占用
systemctl stop "${SERVICE_NAME}" 2>/dev/null || true
# 清理可能残留的单实例锁文件（属主变化时会导致新进程无法写入）
rm -f /tmp/myfirstqt_flask.pid 2>/dev/null || true

# ============================ 1. 安装系统依赖 ============================
echo
log "==================== 步骤 1/8: 安装系统依赖 ===================="
export DEBIAN_FRONTEND=noninteractive
apt-get update -y

apt-get install -y --no-install-recommends \
    python3 python3-venv python3-pip python3-dev \
    build-essential \
    curl ca-certificates sudo cron rsync \
    libgl1 libglib2.0-0 libgomp1 \
    tzdata

# MySQL 服务：Debian 默认提供 default-mysql-server(MariaDB)，Ubuntu 为 mysql-server
apt-get install -y --no-install-recommends mysql-server \
    || apt-get install -y --no-install-recommends default-mysql-server

# 中文字体为可选依赖，缺失不影响部署
apt-get install -y --no-install-recommends fonts-wqy-zenhei fonts-wqy-microhei \
    || warn "中文字体安装失败（图表中文可能显示为方块，可稍后手动安装）"

# ---- Python 版本检查（项目最低 3.8；代码已兼容 3.8+） ----
_PY_VER="$(${PYTHON_BIN} -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || echo "0.0")"
log "系统 Python 版本: ${_PY_VER} (需 >= 3.8)"
if [[ "$(printf '%s\n' "${_PY_VER}" "3.8" | sort -V | head -1)" != "3.8" ]]; then
    err "Python 版本过低（当前 ${_PY_VER}），请升级到 3.8 及以上后重试"
    exit 1
fi
ok "Python 版本就绪: ${_PY_VER} (${PYTHON_BIN})"

# ---- 设置时区为 Asia/Shanghai（A股数据脚本依赖本地日期判断交易日） ----
timedatectl set-timezone Asia/Shanghai 2>/dev/null || \
    ln -sf /usr/share/zoneinfo/Asia/Shanghai /etc/localtime
ok "时区已设置为 Asia/Shanghai"

# 确保 cron 服务可用（定时任务依赖）
systemctl enable --now cron 2>/dev/null || systemctl enable --now crond 2>/dev/null || \
    warn "cron 服务启动失败，请检查 /etc/init.d/cron"
ok "系统依赖安装完成"

# ============================ 2. 创建运行用户与目录 ============================
echo
log "==================== 步骤 2/8: 创建运行用户与部署目录 ===================="
if ! id -u "${APP_USER}" >/dev/null 2>&1; then
    useradd -r -m -d "/home/${APP_USER}" -s /bin/bash "${APP_USER}"
    ok "创建系统用户: ${APP_USER}"
else
    warn "用户 ${APP_USER} 已存在, 跳过创建"
fi

# 拷贝项目文件到部署目录（排除虚拟环境、日志与运行产物，避免覆盖历史数据）
if [[ "${SCRIPT_DIR_NOW}" != "${INSTALL_DIR}" ]]; then
    log "拷贝项目文件 ${SCRIPT_DIR_NOW} -> ${INSTALL_DIR}"
    mkdir -p "${INSTALL_DIR}"
    rsync -a --delete \
        --exclude='.venv' --exclude='venv' \
        --exclude='__pycache__' --exclude='*.pyc' \
        --exclude='cron_logs' --exclude='manual_logs' --exclude='backfill_logs' \
        --exclude='logs' --exclude='outputs' --exclude='reports' \
        --exclude='uploads' --exclude='*.log' \
        --exclude='.git' \
        "${SCRIPT_DIR_NOW}/" "${INSTALL_DIR}/"
    ok "项目文件已拷贝到 ${INSTALL_DIR}"
else
    warn "源目录即部署目录, 跳过拷贝"
fi
mkdir -p "${INSTALL_DIR}/cron_logs" "${INSTALL_DIR}/manual_logs" "${INSTALL_DIR}/logs" "${INSTALL_DIR}/backfill_logs"
# 绑定远程 Git 仓库（.git 不在同步范围内，需在部署目录重新初始化）
bind_git_remote "${INSTALL_DIR}"
chown -R "${APP_USER}:${APP_USER}" "${INSTALL_DIR}"

# ============================ 3. 创建 Python 虚拟环境并安装依赖 ============================
echo
log "==================== 步骤 3/8: 创建 Python 虚拟环境并安装依赖 ===================="
cd "${INSTALL_DIR}"
if [[ ! -x "${INSTALL_DIR}/.venv/bin/python3" ]]; then
    rm -rf "${INSTALL_DIR}/.venv"
    sudo -u "${APP_USER}" "${PYTHON_BIN}" -m venv .venv
    ok "虚拟环境创建于 ${INSTALL_DIR}/.venv"
else
    warn ".venv 已存在, 跳过创建"
fi

VENV_PY="${INSTALL_DIR}/.venv/bin/python3"
VENV_PIP="${INSTALL_DIR}/.venv/bin/pip"
PIP_ARGS=()
[[ -n "${PIP_MIRROR}" ]] && PIP_ARGS=(-i "${PIP_MIRROR}")

log "升级 pip 并安装依赖..."
sudo -u "${APP_USER}" "${VENV_PY}" -m pip install --upgrade pip --quiet "${PIP_ARGS[@]}"

if ! sudo -u "${APP_USER}" "${VENV_PIP}" install -r requirements.txt --no-input "${PIP_ARGS[@]}"; then
    warn "完整依赖安装失败，尝试跳过 OCR 依赖后继续（OCR 为可选能力）"
    grep -vi '^rapidocr' requirements.txt > /tmp/requirements_core.txt
    sudo -u "${APP_USER}" "${VENV_PIP}" install -r /tmp/requirements_core.txt --no-input "${PIP_ARGS[@]}"
    sudo -u "${APP_USER}" "${VENV_PIP}" install rapidocr-onnxruntime --no-input "${PIP_ARGS[@]}" \
        || warn "OCR 依赖安装失败：智能分析页的截图识别功能不可用，其余功能正常"
    rm -f /tmp/requirements_core.txt
fi

# 校验核心依赖（OCR 单独校验，失败仅警告）
log "校验关键 Python 依赖..."
if ! sudo -u "${APP_USER}" "${VENV_PY}" -c \
    "import flask, pymysql, cryptography, pandas, numpy, requests, tushare, akshare, matplotlib; print('  ✅ 关键依赖全部可用')"; then
    err "关键 Python 依赖校验失败，请检查上方 pip 安装日志"
    exit 1
fi
sudo -u "${APP_USER}" "${VENV_PY}" -c "import rapidocr_onnxruntime" >/dev/null 2>&1 \
    || warn "未安装 OCR 依赖，智能分析截图识别功能不可用"
ok "Python 依赖安装完成"

# ============================ 4. 配置 MySQL 并启动 ============================
echo
log "==================== 步骤 4/8: 配置 MySQL ===================="
systemctl enable --now mysql 2>/dev/null || systemctl enable --now mysqld 2>/dev/null || \
    systemctl enable --now mariadb 2>/dev/null || true

log "等待 MySQL 服务就绪..."
for i in $(seq 1 30); do
    if mysqladmin ping -uroot --silent 2>/dev/null || \
       mysqladmin ping -uroot -p"${MYSQL_ROOT_PASSWORD}" --silent 2>/dev/null; then
        ok "MySQL 已启动"
        break
    fi
    sleep 1
    if [[ $i -eq 30 ]]; then
        err "MySQL 启动超时, 请检查: systemctl status mysql"
        exit 1
    fi
done

# root 认证：优先使用 socket 登录设置密码；已设置过密码则直接验证
log "配置 root 密码..."
if mysql -uroot -e "SELECT 1" >/dev/null 2>&1; then
    mysql -uroot <<EOF
ALTER USER 'root'@'localhost' IDENTIFIED BY '${MYSQL_ROOT_PASSWORD}';
FLUSH PRIVILEGES;
EOF
    ok "已设置 MySQL root 密码"
elif mysql -uroot -p"${MYSQL_ROOT_PASSWORD}" -e "SELECT 1" >/dev/null 2>&1; then
    warn "MySQL root 密码已存在, 跳过设置"
else
    err "无法登录 MySQL root。请先手动将 root 密码设置为 ${MYSQL_ROOT_PASSWORD}，或在脚本配置区修改 MYSQL_ROOT_PASSWORD"
    err "  手动重置参考: sudo mysql -uroot  (socket 登录后执行 ALTER USER ...)"
    exit 1
fi

# 统一后续连接参数
MYSQL_CMD=(mysql -uroot -p"${MYSQL_ROOT_PASSWORD}")

log "创建数据库 ${MYSQL_DB_NAME}..."
"${MYSQL_CMD[@]}" <<EOF
CREATE DATABASE IF NOT EXISTS \`${MYSQL_DB_NAME}\` DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
EOF
ok "数据库 ${MYSQL_DB_NAME} 就绪"

# ============================ 5. 同步数据表结构 ============================
echo
log "==================== 步骤 5/8: 同步数据表结构 ===================="
DDL_FILE="${INSTALL_DIR}/init_stock_daily_db/stock_daily_db_ddl.sql"
if [[ ! -f "${DDL_FILE}" ]]; then
    err "DDL 文件不存在: ${DDL_FILE}"
    err "请确认 init_stock_daily_db/stock_daily_db_ddl.sql 在项目中"
    exit 1
fi

# 幂等同步：缺表建表、缺字段补字段；不删除表/字段/数据（可安全重复执行）
log "同步表结构（缺表建表、缺列补列）..."
sudo -u "${APP_USER}" "${VENV_PY}" - "${MYSQL_DB_NAME}" "${DDL_FILE}" "${MYSQL_ROOT_PASSWORD}" <<'PYEOF'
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

# 初始化登录用户表 user_login_t（与 calc_user_login.py 一致，并创建默认账号 luckboy）
log "初始化登录用户表 user_login_t（默认账号 luckboy/luckboy123）..."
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
ok "登录用户表初始化完成（默认账号 luckboy/luckboy123）"

# 初始化股票基础数据 stock_info_t（tushare 拉取全市场股票列表，失败仅提示不阻断）
log "初始化股票基础数据 stock_info_t（tushare stock_basic）..."
TS_TOKEN="228556619d635e28811329f4ecf6c70ae9ab57cc7a4e4d9b3b540ff3"
sudo -u "${APP_USER}" "${VENV_PY}" - "${MYSQL_ROOT_PASSWORD}" "${MYSQL_DB_NAME}" "${TS_TOKEN}" <<'PYEOF'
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
            # 先插入缺失股票，再仅更新基础字段，保留 total_share/total_mv 等已有数据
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
    log "开始回补（耗时较长，可另开终端 tail -f ${INSTALL_DIR}/backfill_logs/*/*.log 查看进度）..."
    if sudo -u "${APP_USER}" "${VENV_PY}" "${INSTALL_DIR}/backfill_history_data.py" \
        --days "${BACKFILL_DAYS}"; then
        ok "历史数据回补完成（日志: ${INSTALL_DIR}/backfill_logs）"
    else
        warn "历史数据回补存在失败步骤，不阻断部署；可稍后手动重跑："
        warn "  sudo -u ${APP_USER} ${VENV_PY} ${INSTALL_DIR}/backfill_history_data.py --days ${BACKFILL_DAYS}"
    fi
fi

# ============================ 7. 配置定时任务 ============================
echo
log "==================== 步骤 7/8: 配置定时任务 ===================="
CRON_PY="${INSTALL_DIR}/run_daily_stock_tasks.py"

if [[ ! -f "${CRON_PY}" ]]; then
    err "定时任务脚本不存在: ${CRON_PY}"
    exit 1
fi

# Python 编排脚本按 __file__ 自行推导部署目录与虚拟环境解释器，无需再改写内部路径
chmod +x "${CRON_PY}"
chown "${APP_USER}:${APP_USER}" "${CRON_PY}"
ok "定时任务脚本: ${CRON_PY}"

# 写入 crontab(保留 APP_USER 已有的其他任务，避免重复)
CRON_CMD="${INSTALL_DIR}/.venv/bin/python3 ${CRON_PY}"
CRON_LINE="${CRON_SCHEDULE} ${CRON_CMD} >> ${INSTALL_DIR}/cron_logs/cron_main_\$(date +\%Y\%m\%d).log 2>&1"
TEMP_CRON="/tmp/crontab_${APP_USER}.txt"
sudo -u "${APP_USER}" crontab -l > "${TEMP_CRON}" 2>/dev/null || echo "" > "${TEMP_CRON}"
# 用脚本名（不带扩展名）过滤，.sh / .py 两种历史条目都能被替换掉
grep -v -F "run_daily_stock_tasks" "${TEMP_CRON}" > "${TEMP_CRON}.new" || true
echo "${CRON_LINE}" >> "${TEMP_CRON}.new"
sudo -u "${APP_USER}" crontab "${TEMP_CRON}.new"
rm -f "${TEMP_CRON}" "${TEMP_CRON}.new"
ok "定时任务已创建: ${CRON_SCHEDULE} ${CRON_CMD}"

# ============================ 8. 配置 systemd 并启动 app.py ============================
echo
log "==================== 步骤 8/8: 配置 systemd 并启动 app.py ===================="
cat > "${SERVICE_FILE}" <<EOF
[Unit]
Description=力矩量化选股平台 Flask App (app.py)
After=network-online.target mysql.service
Wants=network-online.target

[Service]
Type=simple
User=${APP_USER}
WorkingDirectory=${INSTALL_DIR}
Environment=APP_HOST=${APP_HOST}
Environment=APP_PORT=${APP_PORT}
Environment=PYTHONUNBUFFERED=1
Environment=TZ=Asia/Shanghai
ExecStart=${VENV_PY} ${INSTALL_DIR}/app.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

# 应用日志写入 journald（见上方日志命令），避免与 cron_logs 清理冲突
systemctl daemon-reload
systemctl enable "${SERVICE_NAME}"
systemctl restart "${SERVICE_NAME}"

# 健康检查：轮询 /login，最多等待 30 秒
log "等待 app.py 启动..."
APP_OK=0
for i in $(seq 1 30); do
    if curl -fsS -o /dev/null "http://127.0.0.1:${APP_PORT}/login" 2>/dev/null; then
        APP_OK=1
        break
    fi
    sleep 1
done
if [[ "${APP_OK}" -eq 1 ]] && systemctl is-active --quiet "${SERVICE_NAME}"; then
    ok "app.py 已启动: http://127.0.0.1:${APP_PORT}/login"
else
    err "app.py 启动失败或健康检查超时"
    systemctl status "${SERVICE_NAME}" --no-pager -l | tail -20 || true
    journalctl -u "${SERVICE_NAME}" -n 30 --no-pager || true
    exit 1
fi

# 可选：防火墙放行端口（仅 ufw 已启用时）
if [[ "${APP_HOST}" == "0.0.0.0" ]] && command -v ufw >/dev/null 2>&1 && \
   ufw status 2>/dev/null | grep -q "Status: active"; then
    ufw allow "${APP_PORT}/tcp" >/dev/null 2>&1 || true
    ok "ufw 已放行 ${APP_PORT}/tcp"
fi

# ============================ 部署完成总结 ============================
echo
echo -e "${C_GREEN}==================== 部署完成 ====================${C_NC}"
echo
echo "项目目录:        ${INSTALL_DIR}"
echo "运行用户:        ${APP_USER}"
echo "Python 虚拟环境: ${INSTALL_DIR}/.venv"
echo "数据库:          ${MYSQL_DB_NAME} (root/${MYSQL_ROOT_PASSWORD})"
echo "Web 访问:        http://<服务器IP>:${APP_PORT}"
echo "定时任务:        ${CRON_SCHEDULE} (周一到周五 17:00)"
echo "systemd 服务:    ${SERVICE_NAME}"
echo
echo -e "${C_YELLOW}常用命令:${C_NC}"
echo "  查看应用状态:    systemctl status ${SERVICE_NAME}"
echo "  重启应用:        systemctl restart ${SERVICE_NAME}"
echo "  查看应用日志:    journalctl -u ${SERVICE_NAME} -f"
echo "  查看定时任务:    sudo -u ${APP_USER} crontab -l"
echo "  手动运行例行任务: sudo -u ${APP_USER} ${CRON_SH}"
echo "  回补历史数据:    sudo -u ${APP_USER} ${VENV_PY} ${INSTALL_DIR}/backfill_history_data.py --days 300"
echo "  进入项目目录:    cd ${INSTALL_DIR} && source .venv/bin/activate"
echo
echo -e "${C_YELLOW}注意事项:${C_NC}"
echo "  1. 登录账号:  luckboy / luckboy123（部署脚本已初始化 user_login_t）"
echo "  2. tushare token 已硬编码在各 update_*.py / select_*.py 脚本中, 无需单独配置"
echo "  3. MySQL 连接: root/${MYSQL_ROOT_PASSWORD} @ ${MYSQL_DB_NAME}（module_mysql_connection.py 默认参数，如需修改请保持两边一致）"
echo "  4. 时区: Asia/Shanghai（A股数据任务按交易日运行）"
echo "  5. 智能分析图片识别: 页面支持上传截图识别股票并批量生成报告（OCR 依赖已尝试安装）"
echo "  6. 对外访问依赖 APP_HOST=${APP_HOST}；如使用 nginx 反向代理，可改为 127.0.0.1"
echo "  7. 定时任务首次执行需联网拉取 tushare/akshare 数据, 建议在交易日 17:00 后观察 cron_logs 目录"
echo "  8. 首次登录后可到「数据同步与任务监控」页手动触发数据任务补齐历史数据"
echo "  9. 重复执行本脚本不会清空已有数据：表结构按「缺表建表、缺列补列」方式同步"
echo " 10. 步骤 6 会用 backfill_history_data.py 回补最近 ${BACKFILL_DAYS} 天数据（较耗时）；"
echo "     BACKFILL_DAYS=0 可跳过，或部署后手动指定 --start/--end 区间重跑"

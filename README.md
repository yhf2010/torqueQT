# 力矩量化选股平台

基于 Flask + MySQL 的 A 股量化选股与市场研判平台：每日定时抓取全市场行情与资金数据，运行条件选股与相似度选股策略，提供策略结果分析、回测、行业热度、大盘风险指数（MRI）等可视化页面。

- 技术栈：Python 3.8+、Flask、pymysql、pandas/numpy、matplotlib、tushare/akshare、ECharts
- 数据库：MySQL 8（库名默认 `stock_daily_db`，字符集 `utf8mb4`）
- 入口：`app.py`（默认监听 `127.0.0.1:5000`，登录页 `/login`）
- 默认账号：`admin`（部署后请尽快修改）

---

# 第一部分 平台部署

## 0. 部署前准备（通用）

| 项 | 说明 |
|---|---|
| 数据库连接 | 统一在 [module_mysql_connection.py](module_mysql_connection.py) 中配置，默认 `root / 12345678 / stock_daily_db / 3306`；如与现网不一致，请先改此处 |
| 表结构文件 | 项目自带 [init_stock_daily_db/stock_daily_db_ddl.sql](init_stock_daily_db/stock_daily_db_ddl.sql)，用于首次建表。文件已去除 `DROP TABLE`、建表语句改为 `CREATE TABLE IF NOT EXISTS`、种子数据用 `INSERT IGNORE`，**可重复导入**（只保证表与种子数据存在，不修改已有表结构） |
| 目录准备 | 需可写目录：`cron_logs/`（每日任务日志）、`manual_logs/`（手动任务日志）、`backfill_logs/`（历史回补日志）、`logs/` |
| 时区 | 必须为 `Asia/Shanghai`（交易日判断依赖本地日期） |
| 首次数据 | 空库需回补历史数据，否则页面无数据 |

## 1. Linux（Ubuntu 20.04+ / Debian 11+，推荐）

### 1.1 一键部署

```bash
# 项目上传到服务器任意目录后执行
sudo bash deploy_linux.sh

# 可选：指定 PyPI 镜像
PIP_MIRROR=https://pypi.tuna.tsinghua.edu.cn/simple sudo -E bash deploy_linux.sh

# 可选：跳过部署时的历史数据回补（默认回补 300 天）
BACKFILL_DAYS=0 sudo -E bash deploy_linux.sh
```

脚本可重复执行（幂等）。可在 [deploy_linux.sh](deploy_linux.sh) 顶部「配置区」修改：运行用户 `myfirstqt`、部署目录 `/opt/<APP_NAME>`、MySQL root 密码、库名、端口 `5000`、定时表达式 `0 17 * * 1-5`（工作日 17:00）。

脚本共 8 步：

1. **安装系统依赖**：`python3`、`python3-venv/pip/dev`、`mysql-server`（Debian 下为 MariaDB）、`cron`、`rsync`、`curl`，可选中文字体 `fonts-wqy-*`；设置时区为 `Asia/Shanghai`；启用 cron 服务。
2. **创建运行用户与目录**：创建系统用户 `myfirstqt`，项目拷贝到 `/opt/<APP_NAME>`（排除 `.venv`、各类日志目录，避免覆盖历史数据），并确保运行目录可写。
3. **虚拟环境与依赖**：创建 `.venv` 并安装 [requirements.txt](requirements.txt)，随后校验 `flask / pymysql / cryptography / pandas / numpy / requests / tushare / akshare / matplotlib` 是否可用（OCR 依赖 `rapidocr-onnxruntime` 失败仅告警）。
4. **配置 MySQL**：启动 MySQL 服务，设置 root 密码，创建 `stock_daily_db`（`utf8mb4`）。
5. **同步表结构**：解析 `init_stock_daily_db/stock_daily_db_ddl.sql` 做**幂等同步**（缺表建表、缺列补列，不删表不删列），并初始化 `user_login_t` 与默认账号。该 DDL 自身也已幂等（`CREATE TABLE IF NOT EXISTS` + `INSERT IGNORE`），可单独重复导入。
6. **回补历史数据**：`run_update_history.py --days 300`（较耗时，可另开终端 `tail -f backfill_logs/*/*.log` 观察）。失败可稍后手动重跑：
   ```bash
   sudo -u myfirstqt /opt/<APP_NAME>/.venv/bin/python3 /opt/<APP_NAME>/run_update_history.py --days 300
   ```
7. **配置定时任务**：把 [run_daily_stock_tasks.sh](run_daily_stock_tasks.sh) 的 `SCRIPT_DIR` / `VENV_PYTHON` 改为部署路径，并写入 `myfirstqt` 的 crontab（默认工作日 17:00），保留该用户已有的其他任务。
8. **systemd 托管并启动**：生成 `myfirstqt-app.service`（`Restart=always`，日志进 journald），启动后轮询 `/login` 做健康检查，检测到 `ufw` 时放行端口。

部署完成后访问：`http://<服务器IP>:5000/login`

### 1.2 手动部署（与脚本等价，便于自定义）

```bash
# 1) 系统依赖
sudo apt-get update
sudo apt-get install -y python3 python3-venv python3-pip python3-dev mysql-server cron rsync curl
sudo timedatectl set-timezone Asia/Shanghai
sudo systemctl enable --now cron

# 2) 代码与虚拟环境
sudo mkdir -p /opt/myFirstQT && sudo chown -R $USER /opt/myFirstQT
rsync -a --exclude='.venv' --exclude='cron_logs' ./ /opt/myFirstQT/
cd /opt/myFirstQT
python3 -m venv .venv && ./.venv/bin/pip install -r requirements.txt

# 3) 数据库建库与建表
mysql -uroot -p -e "CREATE DATABASE IF NOT EXISTS stock_daily_db DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"
mysql -uroot -p stock_daily_db < init_stock_daily_db/stock_daily_db_ddl.sql

# 4) 首次回补历史数据（耗时较长）
./.venv/bin/python3 run_update_history.py --days 300

# 5) 启动（前台试跑；APP_HOST=0.0.0.0 允许外部访问）
APP_HOST=0.0.0.0 APP_PORT=5000 ./.venv/bin/python3 app.py

# 6) 每日任务（crontab -e 追加）
# 0 17 * * 1-5 /opt/myFirstQT/run_daily_stock_tasks.sh >> /opt/myFirstQT/cron_logs/cron_main_$(date +\%Y\%m\%d).log 2>&1
```

生产环境建议用 systemd（见脚本第 8 步生成的 unit 文件），或用 `nohup`/`supervisor` 托管。

### 1.3 常用运维命令

```bash
sudo systemctl status myfirstqt-app      # 服务状态
sudo systemctl restart myfirstqt-app     # 重启（改完 app.py/后端代码必须重启）
journalctl -u myfirstqt-app -n 100 -f    # 应用日志
sudo -u myfirstqt crontab -l             # 查看定时任务
tail -f cron_logs/cron_main_$(date +%Y%m%d).log   # 每日任务总日志
ls cron_logs/ | tail -20                 # 各步骤明细日志
```

> 注意：`app.py` 与后端 Python 改动需重启服务；仅 `pages/*.html`、`static/*` 改动刷新浏览器即可（必要时 `Ctrl/Cmd+Shift+R` 强刷）。同一端口只允许一个实例（进程内有单实例锁）。

## 2. Windows（Windows 10/11、Server 2019+）

Windows 支持 Git Bash 一键部署，也可按下文手动部署。

### 2.1 一键部署（推荐）

前置：安装 **Python 3.10+**（勾选 `Add python.exe to PATH`）、**MySQL 8.0**（root 密码默认 `12345678`）、**Git for Windows**。

```bash
# 以管理员身份打开 Git Bash，进入项目目录后执行
bash deploy_windows.sh

# 可选：指定 PyPI 镜像
PIP_MIRROR=https://pypi.tuna.tsinghua.edu.cn/simple bash deploy_windows.sh

# 可选：跳过部署时的历史数据回补（默认回补 200 天）
BACKFILL_DAYS=0 bash deploy_windows.sh
```

脚本可重复执行。配置区在 [deploy_windows.sh](deploy_windows.sh) 顶部，可改：`INSTALL_DIR`（默认 `C:\myFirstQT`）、`APP_PORT=5000`、`MYSQL_ROOT_PASSWORD`、`DAILY_TIME=18:00`、`BACKFILL_DAYS=200`。

执行内容：检查 Python/MySQL → 建 `.venv` 并安装依赖 → 用 `init_stock_daily_db/stock_daily_db_ddl.sql` 建库建表并初始化默认账号 `luckboy/luckboy123` → 回补历史数据 → 通过 `schtasks` 注册两个计划任务（`myFirstQT-app` 开机启动应用，`myFirstQT-daily` 工作日 18:00 执行每日任务）→ 启动应用并做健康检查。

常用运维（管理员 Git Bash）：

```bash
MSYS_NO_PATHCONV=1 schtasks /Run /TN myFirstQT-app     # 启动应用
MSYS_NO_PATHCONV=1 schtasks /End /TN myFirstQT-app     # 停止应用
MSYS_NO_PATHCONV=1 schtasks /Run /TN myFirstQT-daily   # 手动执行一次每日任务
```

### 2.2 手动部署（与脚本等价的备选方案）

#### 2.2.1 安装依赖

1. **Python 3.10+**：安装时勾选 `Add python.exe to PATH`。
2. **MySQL 8.0**：安装时设置 root 密码（默认配置用 `12345678`，否则改 [module_mysql_connection.py](module_mysql_connection.py)），字符集选 `utf8mb4`。
3. **Git for Windows**（用于运行 `.sh` 每日任务脚本）或启用 **WSL2**。

#### 2.2.2 部署代码与虚拟环境

```bat
:: 建议放在无空格、无中文、非 OneDrive 同步目录，例如 D:\myFirstQT
cd /d D:\myFirstQT
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
```

OCR 依赖（`rapidocr-onnxruntime`）体积较大，仅图像识别股票代码功能使用，可按需安装。

#### 2.2.3 初始化数据库

```bat
mysql -uroot -p12345678 -e "CREATE DATABASE IF NOT EXISTS stock_daily_db DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"
mysql -uroot -p12345678 stock_daily_db < init_stock_daily_db\stock_daily_db_ddl.sql
```

登录用户表 `user_login_t` 与默认账号 `luckboy / luckboy123` 会在首次启动 `app.py` 时自动创建（`init_user_table()`）；DDL 中的 `INSERT IGNORE` 仅用于保留一条历史 `admin` 种子记录。

#### 2.2.4 首次回补历史数据

```bat
.venv\Scripts\activate
python run_update_history.py --days 300
```

耗时较长，可先小范围试跑（如 `--start 20261201 --end 20261212`）确认数据源可用。

#### 2.2.5 启动服务

```bat
set APP_HOST=0.0.0.0
set APP_PORT=5000
python app.py
```

访问 `http://127.0.0.1:5000/login`。需要开机自启时，可用「任务计划程序」创建“计算机启动时”任务，操作填 `.venv\Scripts\python.exe`，参数填 `app.py`，起始位置填项目目录，并同样通过任务的环境变量或 `.bat` 包装设置 `APP_HOST/APP_PORT`；也可用 `nssm` 注册为 Windows 服务。

若需局域网访问，在「Windows Defender 防火墙 → 入站规则」放行 TCP 5000。

#### 2.2.6 每日定时任务

每日编排脚本是 bash 脚本 [run_daily_stock_tasks.sh](run_daily_stock_tasks.sh)，Windows 下需用 Git Bash 或 WSL2 执行（一键部署脚本已自动注册好计划任务 `myFirstQT-daily`，本节为手动配置方式）：

1. 修改脚本内 `SCRIPT_DIR` 为项目目录（Git Bash 风格路径，如 `/d/myFirstQT`）；
2. 修改 `VENV_PYTHON` 为 Windows 虚拟环境解释器，例如 `"${SCRIPT_DIR}/.venv/Scripts/python.exe"`；
3. 「任务计划程序」新建任务：触发器设为每周一至周五 18:00，操作为
   `"C:\Program Files\Git\bin\bash.exe" -lc "/d/myFirstQT/run_daily_stock_tasks.sh >> /d/myFirstQT/cron_logs/cron_main_$(date +\%Y\%m\%d).log 2>&1"`。

不配置定时任务时，也可在页面「手动任务」中按需执行各步骤，「任务与数据监控」页可查看执行状态与日志。

> 建议 Windows 仅用于开发/单机试用；长期稳定运行优先使用 Linux 服务器。

## 3. macOS（macOS 11+，Intel / Apple Silicon）

macOS 支持 Homebrew + launchd 一键部署。**不要用 `sudo` 运行**：Homebrew 与 launchd 都需要以登录用户身份执行（需要密码时脚本内部会提示）。

### 3.1 一键部署

```bash
# 在项目根目录执行
bash deploy_mac.sh

# 可选：指定 PyPI 镜像
PIP_MIRROR=https://pypi.tuna.tsinghua.edu.cn/simple bash deploy_mac.sh

# 可选：跳过部署时的历史数据回补（默认回补 200 天）
BACKFILL_DAYS=0 bash deploy_mac.sh

# 可选：自定义部署目录 / 每日执行时间
INSTALL_DIR=$HOME/quant DAILY_TIME=17:30 bash deploy_mac.sh
```

脚本可重复执行（幂等）。可在 [deploy_mac.sh](deploy_mac.sh) 顶部「配置区」修改：部署目录 `INSTALL_DIR`（默认 `$HOME/myFirstQT`）、`APP_HOST=127.0.0.1`、`APP_PORT=5000`、`MYSQL_ROOT_PASSWORD`、`DAILY_TIME=18:00`、`BACKFILL_DAYS=200`。

脚本共 8 步：

1. **检查环境依赖**：校验 macOS 与非 root；自动定位/安装 Homebrew、Python 3.8+、MySQL（`brew install`）。
2. **拷贝项目文件**：项目拷贝到 `INSTALL_DIR`（排除 `.venv`、各类日志目录与 `.git`，避免覆盖历史数据），并创建 `cron_logs/`、`manual_logs/`、`logs/`、`backfill_logs/`。
3. **虚拟环境与依赖**：创建 `.venv` 并安装 [requirements.txt](requirements.txt)，校验核心依赖（OCR 依赖 `rapidocr-onnxruntime` 失败仅告警）。
4. **配置 MySQL**：`brew services start mysql`，等待就绪后设置 root 密码并创建 `stock_daily_db`（`utf8mb4`）。
5. **同步表结构与初始化数据**：幂等同步 DDL（缺表建表、缺列补列），初始化 `user_login_t`（默认账号 `luckboy/luckboy123`）与 `stock_info_t`。
6. **回补历史数据**：`run_update_history.py --days 200`（较耗时，可 `tail -f backfill_logs/*/*.log` 观察）。
7. **配置每日定时任务**：写入 `~/Library/LaunchAgents/com.luckboy.dailystocktasks.plist`（工作日 `DAILY_TIME` 执行 [run_daily_stock_tasks.sh](run_daily_stock_tasks.sh)），并通过 `launchctl bootstrap` 加载（旧系统回退 `launchctl load -w`）。
8. **配置应用开机自启**：写入 `~/Library/LaunchAgents/com.luckboy.myfirstqt.app.plist`（`RunAtLoad` + `KeepAlive`），启动后轮询 `/login` 做健康检查。

> 定时任务的 Label 与路径和 [module_cron_schedule.py](module_cron_schedule.py) 保持一致，因此「任务与数据监控」页可直接读取/修改执行时间（会写回上面的 plist 并重载 launchd）。

部署完成后访问：`http://127.0.0.1:5000/login`，默认账号 `luckboy / luckboy123`。

常用命令：

```bash
launchctl list | grep com.luckboy                                   # 查看任务
launchctl kickstart -k gui/$(id -u)/com.luckboy.myfirstqt.app       # 启动/重启应用
launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/com.luckboy.myfirstqt.app.plist   # 停止应用
tail -f ~/myFirstQT/logs/app.log                                    # 应用日志
bash ~/myFirstQT/run_daily_stock_tasks.sh                           # 手动跑一次例行任务
launchctl kickstart -k gui/$(id -u)/com.luckboy.dailystocktasks     # 立即触发定时任务
```

### 3.2 手动部署（与脚本等价的备选方案）

```bash
# 1) 依赖
brew install python mysql
brew services start mysql

# 2) 虚拟环境与依赖
cd ~/myFirstQT
python3 -m venv .venv
.venv/bin/python3 -m pip install -U pip
.venv/bin/python3 -m pip install -r requirements.txt

# 3) 建库（root 密码需与 module_mysql_connection.py 一致）
mysql -uroot -p -e "CREATE DATABASE IF NOT EXISTS stock_daily_db DEFAULT CHARACTER SET utf8mb4;"
mysql -uroot -p stock_daily_db < init_stock_daily_db/stock_daily_db_ddl.sql

# 4) 回补历史数据
PYTHONIOENCODING=utf-8 .venv/bin/python3 run_update_history.py --days 200

# 5) 启动应用（长期运行建议用 launchd plist，参考一键部署脚本第 8 步）
PYTHONIOENCODING=utf-8 PYTHONUTF8=1 .venv/bin/python3 app.py
```

不配置定时任务时，也可在页面「手动任务」中按需执行各步骤，「任务与数据监控」页可查看执行状态与日志。

---

# 第二部分 平台功能介绍

## 1. 总体结构

- **展示层**：Flask 渲染 `pages/*.html` 多页面 + `static/` 公共 JS/CSS（含可复用的 K 线图组件与浮层）
- **接口层**：`app.py` 提供 REST 接口（行情、策略、分析、监控、任务等），统一登录鉴权
- **计算层**：独立 Python 脚本按命名规范组织，可命令行单独运行，也可被页面/定时任务调用
- **数据层**：MySQL 存全市场行情、财务、资金、策略选股结果；部分报表结果另存 JSON 供页面直读

脚本前缀约定：`select_*`（条件选股策略）、`find_*similar*`（以股选股/相似度策略）、`update_*`（数据抓取更新）、`calc_*`（计算与统计）、`report_*`（报表生成）、`module_*`（可复用模块）。

## 2. 策略选股与分析

顶部导航「策略选股与分析」下为 4 个并列页签：

### 2.1 策略选股结果

- 卡片式展示全部条件选股策略（`select_*.py`），每张卡片含策略说明与参数表单（股票池、日期区间、指标阈值等）
- 一键运行：后台以子进程执行脚本，实时回显日志进度，完成后展示结果表
- 结果表支持排序、分页、下载 CSV、加入我的股票池；点击任意行弹出该股 K 线浮层
- 结果自动入库 `strategy_selected_stock_daily_t`（股票、策略名、相似度、行业分类），可复核历史选股

### 2.2 以股选股

以「模板股票」为基准，寻找走势/量价相似的其他股票，内置 3 个相似度策略：

| 策略名称 | 算法 | 关键参数 |
|---|---|---|
| 余弦量价特征相似选股 | 量价特征向量余弦相似度 | 模板股票、起止日期（默认近 30 个交易日）、相似度阈值（默认 0.75） |
| DTW量价形态相似选股 | 归一化 + 带约束 DTW 的形态匹配 | 模板股票、起止日期、相似度阈值 |
| 5日均线相似选股 | 5 日均线 + 成交量节奏相似度 | 模板股票、起止日期、相似度阈值 |

- 模板股票支持输入**代码（含/不含后缀）或名称**，自动解析为 `ts_code`
- 结果列表第一行固定展示模板股票（相似度 1.0000，高亮“模板”标记），其余按相似度降序
- 表格列：股票代码、股票名称、策略名称、相似度、行业分类、短线强弱得分；支持按列排序
- 支持按**策略名称**筛选，筛选对表格、分页、计数与 CSV 导出一致生效
- 点击行打开该股 K 线浮层

### 2.3 策略结果分析

按策略聚合选股命中后的表现（如 10 日平均涨幅、胜率、样本数），数据来自 `strategy_result_analysis_t`，由每日任务统计生成，用于评估各策略近期有效性。

### 2.4 策略回测

对选中策略与日期区间做历史回测（收益、回撤、命中率等），用于参数对比与策略取舍。

### 2.5 策略管理

- **新建策略**：在线填写/生成策略脚本骨架与参数定义
- **我的策略**：查看、维护自建策略
- **选股策略**：全部策略总览与入口导航

## 3. 个股分析

- **个股详情 / 个股数据详情**：行情快照、财务与估值、资金流、筹码、K 线图组件（指标栏含区间涨跌幅、近一年涨跌幅、换手率、量比等），支持日/周/月与复权切换
- **智能分析**：聚合行情、技术指标、资金、两融、筹码、研报资讯等多数据源，输出结构化 HTML 分析报告（单次调用耗时较长，需串行取数）

## 4. 股票池与监控

- **我的股票池**：自选股增删、分组与批量查看，可从选股结果一键加入
- **股票监控**：按触发规则（价格/涨跌幅/量能/技术指标等）盯盘，规则命中后记录事件
- **手动任务**：按需触发数据更新、选股、统计等任务，逐步展示日志，与每日任务共用同一套脚本

## 5. 市场研判

- **行业热度**：各行业成交额、涨跌幅、资金净流入与热度排名（`industry_heat_daily_t`），含趋势图
- **大盘指标概览**：指数估值（PE）、成交额、涨跌家数、两融余额等大盘指标体系与历史对比
- **ETF 专区**：ETF 行情、份额变化与资金流向
- **A股大盘风险指数 MRI**：多维度风险度量（成交额占比、拥挤度、估值分位、资金面等）合成风险指数，含指标构成、分位与历史曲线；配套「A股大盘风险指标体系说明」页解释每个指标口径
- **股票短期强弱指标体系说明**：短线强弱分数的计算口径与用法
- **高胜率短线选股策略总结**：短线策略规则沉淀与复盘

## 6. 数据与运维

- **任务与数据监控**：每日任务 34 个步骤的执行状态、耗时、成功/失败、明细日志（`cron_logs/`）与数据表最新日期检查
- **历史数据初始化**：按日期区间回补行情、财务、资金、龙虎榜、期货持仓等历史数据，可单步重跑；单步失败默认每 3 分钟自动重试直至成功（`run_update_history.py --retry-interval 180`，传 `0` 可关闭重试，`--fail-fast` 则失败即停）
- **数据完整性监控**：检查各表最新交易日、缺口与异常，及时发现抓取失败
- **登录鉴权**：`user_login_t` 账号密码（SHA-256）登录，接口统一校验会话
- **关于我们**：平台说明与免责声明

## 7. 关键数据表

| 表 | 用途 |
|---|---|
| `stock_daily_t` | 全市场日线行情（前复权因子、成交额、换手率等） |
| `stock_info_t` | 股票基础信息（名称、行业、板块、上市日期等） |
| `strategy_selected_stock_daily_t` | 策略选股结果（`strategy` 支持多策略逗号串，`similarity` 相似度，`industry` JSON 行业数组） |
| `strategy_result_analysis_t` | 策略选股后表现统计（按策略/日期聚合） |
| `industry_heat_daily_t` | 行业热度日报 |
| `cffex_position_daily_t` | 中金所股指期货（IF/IH/IC/IM）会员持仓 |
| `user_login_t` | 登录账号 |

## 8. 免责声明

平台输出的选股结果、相似度评分、风险指数与回测统计均为基于历史数据的量化计算结果，不构成任何投资建议。数据来自第三方公开接口，可能存在缺失、延迟或错误，请自行核实后决策。
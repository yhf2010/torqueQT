-- MySQL dump 10.13  Distrib 9.7.1, for macos14.8 (x86_64)
--
-- Host: 127.0.0.1    Database: stock_daily_db
-- ------------------------------------------------------
-- Server version	9.7.0

/*!40101 SET @OLD_CHARACTER_SET_CLIENT=@@CHARACTER_SET_CLIENT */;
/*!40101 SET @OLD_CHARACTER_SET_RESULTS=@@CHARACTER_SET_RESULTS */;
/*!40101 SET @OLD_COLLATION_CONNECTION=@@COLLATION_CONNECTION */;
/*!50503 SET NAMES utf8mb4 */;
/*!40103 SET @OLD_TIME_ZONE=@@TIME_ZONE */;
/*!40103 SET TIME_ZONE='+00:00' */;
/*!40014 SET @OLD_UNIQUE_CHECKS=@@UNIQUE_CHECKS, UNIQUE_CHECKS=0 */;
/*!40014 SET @OLD_FOREIGN_KEY_CHECKS=@@FOREIGN_KEY_CHECKS, FOREIGN_KEY_CHECKS=0 */;
/*!40101 SET @OLD_SQL_MODE=@@SQL_MODE, SQL_MODE='NO_AUTO_VALUE_ON_ZERO' */;
/*!40111 SET @OLD_SQL_NOTES=@@SQL_NOTES, SQL_NOTES=0 */;

--
-- Table structure for table `backtest_task_t`
--

/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `backtest_task_t` (
  `task_id` varchar(40) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '任务ID',
  `account` varchar(50) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '提交账号',
  `task_name` varchar(200) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '任务名称 账号-策略_日期范围',
  `strategy` varchar(128) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '策略名称',
  `strategy_file` varchar(100) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '对应策略py文件名',
  `start_date` varchar(8) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '回测起始日期YYYYMMDD',
  `end_date` varchar(8) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '回测结束日期YYYYMMDD',
  `status` varchar(16) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'running' COMMENT 'running/done/failed',
  `stage` varchar(16) COLLATE utf8mb4_unicode_ci DEFAULT 'queued' COMMENT 'queued/scanning/computing/done/failed',
  `progress_done` int DEFAULT NULL COMMENT '已扫描交易日数',
  `progress_total` int DEFAULT NULL COMMENT '总交易日数',
  `progress_current_date` varchar(8) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '当前扫描交易日',
  `error` text COLLATE utf8mb4_unicode_ci COMMENT '失败原因',
  `saved` tinyint NOT NULL DEFAULT '0' COMMENT '结果是否已写入结果表',
  `start_time` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '任务开始时间',
  `end_time` datetime DEFAULT NULL COMMENT '任务结束时间',
  `duration` decimal(10,1) DEFAULT NULL COMMENT '耗时秒',
  `update_time` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  PRIMARY KEY (`task_id`),
  KEY `idx_account` (`account`,`start_time`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='策略回测任务注册表';
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- Table structure for table `boll_daily_t`
--

/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `boll_daily_t` (
  `ts_code` varchar(20) NOT NULL COMMENT '股票代码',
  `trade_date` varchar(8) NOT NULL COMMENT '交易日期',
  `close_qfq` double DEFAULT NULL COMMENT '前复权收盘价(计算输入)',
  `boll_mid` double DEFAULT NULL COMMENT 'BOLL中轨=MA20',
  `boll_up` double DEFAULT NULL COMMENT 'BOLL上轨=MID+2SD',
  `boll_low` double DEFAULT NULL COMMENT 'BOLL下轨=MID-2SD',
  `width_pct` double DEFAULT NULL COMMENT '带宽%=(UP-LOW)/MID*100',
  `pctb` double DEFAULT NULL COMMENT '%B=(C-LOW)/(UP-LOW)*100',
  `win_start` varchar(8) DEFAULT NULL COMMENT '窗口首日',
  `win_bars` int DEFAULT NULL COMMENT '窗口内K线数',
  `miss_days` int DEFAULT NULL COMMENT '窗口内缺失交易日数',
  `span_days` int DEFAULT NULL COMMENT '窗口首尾自然日跨度',
  `adj_last` double DEFAULT NULL COMMENT '所用最新复权因子',
  `calc_time` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '计算时间',
  PRIMARY KEY (`ts_code`,`trade_date`),
  KEY `idx_date` (`trade_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='股票布林轨日线(基于stock_daily_t自算)';
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- Table structure for table `cffex_position_daily_t`
--

/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `cffex_position_daily_t` (
  `trading_day` varchar(8) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '交易日期YYYYMMDD',
  `instrument` varchar(16) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '合约代码，如IF2611',
  `product` varchar(8) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '品种代码：IF/IH/IC/IM',
  `product_cn` varchar(40) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '品种中文名',
  `is_main` tinyint NOT NULL DEFAULT '0' COMMENT '是否主力合约（当日成交量合计最大）：1是/0否',
  `long_total` int DEFAULT NULL COMMENT '前20名会员持买单量（多头）合计（手）',
  `long_chg` int DEFAULT NULL COMMENT '多头比上交易日增减合计（手，官方口径）',
  `short_total` int DEFAULT NULL COMMENT '前20名会员持卖单量（空头）合计（手）',
  `short_chg` int DEFAULT NULL COMMENT '空头比上交易日增减合计（手，官方口径）',
  `net_position` int DEFAULT NULL COMMENT '净持仓=多头合计-空头合计（手）',
  `net_chg` int DEFAULT NULL COMMENT '净持仓变化=多头增减-空头增减（手）',
  `long_ratio` decimal(6,4) DEFAULT NULL COMMENT '多头占比=多头/(多头+空头)',
  `volume_total` int DEFAULT NULL COMMENT '前20名会员成交量合计（手）',
  `volume_chg` int DEFAULT NULL COMMENT '成交量比上交易日增减合计（手）',
  `data_source` varchar(100) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '数据来源',
  `update_time` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  PRIMARY KEY (`trading_day`,`instrument`),
  KEY `idx_product_day` (`product`,`trading_day`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='中金所股指期货多空持仓（前20名会员）数据表';
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- Table structure for table `em_board_daily_t`
--

/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `em_board_daily_t` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `board_code` varchar(16) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '东财板块代码(BK开头)',
  `board_name` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '板块名称',
  `board_type` varchar(8) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '板块类型: 行业/概念',
  `trade_date` varchar(8) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '交易日期(YYYYMMDD)',
  `pct_chg` decimal(6,2) DEFAULT NULL COMMENT '涨跌幅(%)',
  `turnover_rate` decimal(10,4) DEFAULT NULL COMMENT '换手率(%)',
  `main_net_inflow` decimal(20,2) DEFAULT NULL COMMENT '主力净流入(元)',
  `up_count` int DEFAULT NULL COMMENT '上涨家数',
  `down_count` int DEFAULT NULL COMMENT '下跌家数',
  `leading_stock` varchar(32) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '领涨股名称',
  `total_mv` decimal(20,2) DEFAULT NULL COMMENT '总市值(元)',
  `created_at` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `update_time` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_board_date` (`board_code`,`trade_date`),
  KEY `idx_date_type` (`trade_date`,`board_type`)
) ENGINE=InnoDB AUTO_INCREMENT=44 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='东方财富行业/概念板块当日快照表';
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- Table structure for table `etf_basic_t`
--

/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `etf_basic_t` (
  `ts_code` varchar(10) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT 'ETF代码',
  `csname` varchar(60) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT 'ETF简称',
  `extname` varchar(60) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT 'ETF扩展简称',
  `cname` varchar(120) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT 'ETF全称',
  `index_code` varchar(20) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '跟踪指数代码',
  `index_name` varchar(60) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '跟踪指数名称',
  `setup_date` varchar(8) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '成立日期',
  `list_date` varchar(8) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '上市日期',
  `list_status` varchar(4) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '上市状态：L上市 D退市 P暂停',
  `exchange` varchar(4) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '交易所：SH上交所 SZ深交所',
  `mgr_name` varchar(40) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '管理人',
  `custod_name` varchar(80) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '托管人',
  `mgt_fee` decimal(6,3) DEFAULT NULL COMMENT '管理费(%)',
  `etf_type` varchar(20) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT 'ETF类型',
  `update_time` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',
  `category_level_1` varchar(30) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `category_level_2` varchar(50) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  PRIMARY KEY (`ts_code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='ETF基础信息表';
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- Table structure for table `etf_daily_t`
--

/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `etf_daily_t` (
  `ts_code` varchar(10) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT 'ETF代码',
  `trade_date` varchar(8) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '交易日期',
  `pre_close` decimal(10,4) DEFAULT NULL COMMENT '前收盘价',
  `open` decimal(10,4) DEFAULT NULL COMMENT '开盘价',
  `high` decimal(10,4) DEFAULT NULL COMMENT '最高价',
  `low` decimal(10,4) DEFAULT NULL COMMENT '最低价',
  `close` decimal(10,4) DEFAULT NULL COMMENT '收盘价',
  `change` decimal(10,4) DEFAULT NULL COMMENT '涨跌额',
  `pct_chg` decimal(8,3) DEFAULT NULL COMMENT '涨跌幅(%)',
  `vol` decimal(20,4) DEFAULT NULL COMMENT '成交量(手)',
  `amount` decimal(20,4) DEFAULT NULL COMMENT '成交额(千元)',
  `update_time` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',
  PRIMARY KEY (`ts_code`,`trade_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='ETF日线行情表';
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- Table structure for table `etf_line_t`
--

/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `etf_line_t` (
  `ts_code` varchar(20) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL COMMENT 'ETF代码',
  `resistance_levels` text CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci COMMENT '压力位列表(JSON数组)',
  `support_levels` text CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci COMMENT '支撑位列表(JSON数组)',
  `trend_lines` text CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci COMMENT '趋势线列表(JSON数组，元素为{s:[日期,价格],e:[日期,价格]})',
  `update_time` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  `slope_lines` text COLLATE utf8mb4_unicode_ci COMMENT '均线斜率线(JSON: {"data":[{line_type,start_date,end_date,slope}]})',
  `forecast_lines` text COLLATE utf8mb4_unicode_ci,
  PRIMARY KEY (`ts_code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='ETF K线手工标注线（压力/支撑/趋势）';
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- Table structure for table `exchange_market_overview_t`
--

/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `exchange_market_overview_t` (
  `trade_date` varchar(8) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '交易日期YYYYMMDD',
  `exchange` varchar(8) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '交易所：SSE上交所/SZSE深交所',
  `board_type` varchar(12) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '板块：全市场/主板/科创板/创业板',
  `company_count` int DEFAULT NULL COMMENT '上市公司数（家）',
  `listed_count` int DEFAULT NULL COMMENT '上市证券/股票数（只）',
  `total_mv` decimal(18,2) DEFAULT NULL COMMENT '总市值（亿元）',
  `float_mv` decimal(18,2) DEFAULT NULL COMMENT '流通市值（亿元）',
  `total_amount` decimal(18,2) DEFAULT NULL COMMENT '成交金额（亿元）',
  `total_volume` decimal(20,2) DEFAULT NULL COMMENT '成交量（万股，仅深交所）',
  `total_shares` decimal(18,2) DEFAULT NULL COMMENT '总股本（亿股，仅上交所）',
  `float_shares` decimal(18,2) DEFAULT NULL COMMENT '流通股本（亿股，仅上交所）',
  `avg_pe` decimal(12,4) DEFAULT NULL COMMENT '平均市盈率（倍）',
  `data_source` varchar(255) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '数据来源URL',
  `update_time` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  PRIMARY KEY (`trade_date`,`exchange`,`board_type`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='沪深交易所市场总貌分板块数据表';
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- Table structure for table `find_similar_result_t`
--

/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `find_similar_result_t` (
  `batch_no` varchar(64) NOT NULL COMMENT '批次号(一次运行)',
  `script` varchar(120) NOT NULL COMMENT '选股脚本文件名',
  `strategy_name` varchar(120) NOT NULL COMMENT '策略名称',
  `template_code` varchar(16) DEFAULT NULL COMMENT '模版股票代码',
  `template_name` varchar(50) DEFAULT NULL COMMENT '模版股票名称',
  `start_date` varchar(10) DEFAULT NULL COMMENT '查询开始日期',
  `end_date` varchar(10) DEFAULT NULL COMMENT '查询结束日期',
  `result_date` varchar(8) DEFAULT NULL COMMENT '结果交易日',
  `threshold` varchar(24) DEFAULT NULL COMMENT '相似度阈值',
  `ts_code` varchar(12) NOT NULL COMMENT '股票代码',
  `stock_name` varchar(50) DEFAULT NULL COMMENT '股票名称',
  `similarity` float DEFAULT NULL COMMENT '相似度(0~1)',
  `rank_no` int DEFAULT NULL COMMENT '批次内排名',
  `is_template` tinyint NOT NULL DEFAULT '0' COMMENT '是否模版股票本身',
  `industry` varchar(120) DEFAULT NULL COMMENT '行业分类',
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`batch_no`,`ts_code`),
  KEY `idx_script_created` (`script`,`created_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='以股选股批次结果表';
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- Table structure for table `index_breadth_daily_t`
--

/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `index_breadth_daily_t` (
  `trade_date` varchar(8) NOT NULL COMMENT '交易日 YYYYMMDD',
  `index_code` varchar(20) NOT NULL COMMENT '指数代码',
  `index_name` varchar(40) DEFAULT NULL COMMENT '指数名称',
  `stock_count` int DEFAULT '0' COMMENT '参与统计的成分股数',
  `up_count` int DEFAULT '0' COMMENT '上涨家数',
  `down_count` int DEFAULT '0' COMMENT '下跌家数',
  `flat_count` int DEFAULT '0' COMMENT '平盘家数',
  `median_pct` decimal(10,4) DEFAULT NULL COMMENT '涨跌幅中位数(%)',
  `ratio` decimal(10,4) DEFAULT NULL COMMENT '涨跌比=上涨/下跌',
  `update_time` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',
  PRIMARY KEY (`trade_date`,`index_code`),
  KEY `idx_breadth_index_date` (`index_code`,`trade_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- Table structure for table `index_daily_t`
--

/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `index_daily_t` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `ts_code` varchar(10) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '指数代码',
  `trade_date` varchar(8) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '交易日期',
  `open` decimal(10,2) DEFAULT NULL COMMENT '开盘价',
  `high` decimal(10,2) DEFAULT NULL COMMENT '最高价',
  `low` decimal(10,2) DEFAULT NULL COMMENT '最低价',
  `close` decimal(10,2) DEFAULT NULL COMMENT '收盘价',
  `pre_close` decimal(10,2) DEFAULT NULL COMMENT '前收盘价',
  `change` decimal(10,2) DEFAULT NULL COMMENT '涨跌额',
  `pct_chg` decimal(6,2) DEFAULT NULL COMMENT '涨跌幅(%)',
  `vol` bigint DEFAULT NULL COMMENT '成交量(手)',
  `amount` decimal(18,2) DEFAULT NULL COMMENT '成交额(千元)',
  `created_at` timestamp NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `update_time` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_ts_date` (`ts_code`,`trade_date`)
) ENGINE=InnoDB AUTO_INCREMENT=36118 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='指数日线数据表';
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- Table structure for table `index_member_t`
--

/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `index_member_t` (
  `index_code` varchar(20) NOT NULL COMMENT '指数代码',
  `index_name` varchar(40) DEFAULT NULL COMMENT '指数名称',
  `ts_code` varchar(20) NOT NULL COMMENT '成分股代码',
  `weight` decimal(10,4) DEFAULT NULL COMMENT '权重(%)',
  `trade_date` varchar(8) DEFAULT NULL COMMENT '权重月份日期(YYYYMMDD)',
  `update_time` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',
  PRIMARY KEY (`index_code`,`ts_code`),
  KEY `idx_index_member_ts_code` (`ts_code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- Table structure for table `industry_heat_daily_t`
--

/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `industry_heat_daily_t` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `trade_date` varchar(8) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '交易日期(YYYYMMDD)',
  `board_name` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '板块名称',
  `stock_count` int NOT NULL COMMENT '行业股票家数',
  `turnover_ratio` decimal(12,6) DEFAULT NULL COMMENT '总成交额/总市值',
  `up_down_ratio` decimal(12,4) DEFAULT NULL COMMENT '涨/跌比例',
  `up_over_8pct` int DEFAULT NULL COMMENT '涨幅>8%只数',
  `down_over_5pct` int DEFAULT NULL COMMENT '跌幅>5%只数',
  `pct_median` decimal(10,4) DEFAULT NULL COMMENT '涨幅中位数(%)',
  `up_ratio` decimal(8,4) DEFAULT NULL COMMENT '上涨只数/总家数',
  `avg_short_strength` decimal(10,4) DEFAULT NULL COMMENT '平均短线强弱得分',
  `heat_score` decimal(14,4) DEFAULT NULL COMMENT '综合打分',
  `created_at` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `update_time` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_date_board` (`trade_date`,`board_name`),
  KEY `idx_date_score` (`trade_date`,`heat_score`)
) ENGINE=InnoDB AUTO_INCREMENT=40298 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='行业短线热度分析表';
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- Table structure for table `market_overview_metric_daily_t`
--

/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `market_overview_metric_daily_t` (
  `trade_date` varchar(8) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '交易日期YYYYMMDD',
  `metric_key` varchar(10) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '指标编号(A1-A4,B1-B7,C1-C4)',
  `metric_group` varchar(20) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '指标分类(短线技术/资金面/估值)',
  `metric_name` varchar(100) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '指标名称',
  `metric_value` decimal(20,4) DEFAULT NULL COMMENT '指标值',
  `metric_unit` varchar(10) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '单位(%,亿元,倍,家)',
  `metric_source` varchar(100) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '数据来源',
  `metric_status` varchar(20) COLLATE utf8mb4_unicode_ci DEFAULT 'ok' COMMENT '状态(ok/approx/missing)',
  `metric_note` varchar(500) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '备注',
  `update_time` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  PRIMARY KEY (`trade_date`,`metric_key`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='大盘指标每日快照表';
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- Table structure for table `my_stock_t`
--

/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `my_stock_t` (
  `id` int NOT NULL AUTO_INCREMENT COMMENT '主键ID',
  `account` varchar(50) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '账号',
  `ts_code` varchar(12) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '股票代码',
  `stock_name` varchar(50) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '股票名称',
  `selected_date` varchar(8) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '入选日期YYYYMMDD',
  `buy_price` decimal(10,3) DEFAULT NULL COMMENT '买入价格',
  `strategy_name` varchar(128) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '入选策略名称',
  `note` varchar(255) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '备注',
  `is_top` tinyint(1) NOT NULL DEFAULT '0' COMMENT '是否置顶：1置顶 0普通',
  `top_time` datetime DEFAULT NULL COMMENT '置顶时间（置顶行按此倒序）',
  `tag` varchar(20) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT '' COMMENT '股票标签：短线波段/中线观察/长线慢买，默认空',
  `create_time` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `update_time` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_account_stock` (`account`,`ts_code`)
) ENGINE=InnoDB AUTO_INCREMENT=173 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='用户股票池表';
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- Table structure for table `rzrq_ye_t`
--

/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `rzrq_ye_t` (
  `trade_date` varchar(8) COLLATE utf8mb4_unicode_ci NOT NULL,
  `exchange_id` varchar(10) COLLATE utf8mb4_unicode_ci NOT NULL,
  `rzye` decimal(20,2) DEFAULT NULL,
  `rzmre` decimal(20,2) DEFAULT NULL,
  `rzche` decimal(20,2) DEFAULT NULL,
  `rqye` decimal(20,2) DEFAULT NULL,
  `rqmcl` decimal(20,2) DEFAULT NULL,
  `rzrqye` decimal(20,2) DEFAULT NULL,
  `rqyl` decimal(20,2) DEFAULT NULL,
  `update_time` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',
  PRIMARY KEY (`trade_date`,`exchange_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- Table structure for table `stock_daily_basic_info_t`
--

/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `stock_daily_basic_info_t` (
  `ts_code` varchar(16) NOT NULL COMMENT '股票代码',
  `trade_date` varchar(8) NOT NULL COMMENT '交易日期',
  `close` double DEFAULT NULL COMMENT '当日收盘价',
  `turnover_rate` double DEFAULT NULL COMMENT '换手率(%)',
  `turnover_rate_f` double DEFAULT NULL COMMENT '换手率(自由流通股)',
  `volume_ratio` double DEFAULT NULL COMMENT '量比',
  `pe` double DEFAULT NULL COMMENT '市盈率(总市值/净利润)',
  `pe_ttm` double DEFAULT NULL COMMENT '市盈率TTM',
  `pb` double DEFAULT NULL COMMENT '市净率',
  `ps` double DEFAULT NULL COMMENT '市销率',
  `ps_ttm` double DEFAULT NULL COMMENT '市销率TTM',
  `dv_ratio` double DEFAULT NULL COMMENT '股息率(%)',
  `dv_ttm` double DEFAULT NULL COMMENT '股息率TTM(%)',
  `total_share` double DEFAULT NULL COMMENT '总股本(万股)',
  `float_share` double DEFAULT NULL COMMENT '流通股本(万股)',
  `free_share` double DEFAULT NULL COMMENT '自由流通股本(万股)',
  `total_mv` double DEFAULT NULL COMMENT '总市值(万元)',
  `circ_mv` double DEFAULT NULL COMMENT '流通市值(万元)',
  `update_time` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',
  PRIMARY KEY (`ts_code`,`trade_date`),
  KEY `idx_trade_date` (`trade_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='股票每日基本交易指标';
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- Table structure for table `stock_daily_boll_t`
--

/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `stock_daily_boll_t` (
  `ts_code` varchar(20) NOT NULL COMMENT '股票代码',
  `trade_date` varchar(8) NOT NULL COMMENT '交易日期',
  `close_qfq` double DEFAULT NULL COMMENT '前复权收盘价(计算输入)',
  `boll_mid` double DEFAULT NULL COMMENT 'BOLL中轨=MA20',
  `boll_up` double DEFAULT NULL COMMENT 'BOLL上轨=MID+2SD',
  `boll_low` double DEFAULT NULL COMMENT 'BOLL下轨=MID-2SD',
  `width_pct` double DEFAULT NULL COMMENT '带宽%=(UP-LOW)/MID*100',
  `pctb` double DEFAULT NULL COMMENT '%B=(C-LOW)/(UP-LOW)*100',
  `win_start` varchar(8) DEFAULT NULL COMMENT '窗口首日',
  `win_bars` int DEFAULT NULL COMMENT '窗口内K线数',
  `miss_days` int DEFAULT NULL COMMENT '窗口内缺失交易日数',
  `span_days` int DEFAULT NULL COMMENT '窗口首尾自然日跨度',
  `adj_last` double DEFAULT NULL COMMENT '所用最新复权因子',
  `calc_time` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '计算时间',
  PRIMARY KEY (`ts_code`,`trade_date`),
  KEY `idx_date` (`trade_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='股票布林轨日线(基于stock_daily_t自算)';
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- Table structure for table `stock_daily_factor_t`
--

/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `stock_daily_factor_t` (
  `ts_code` varchar(16) NOT NULL COMMENT '股票代码',
  `trade_date` varchar(8) NOT NULL COMMENT '交易日期',
  `close` double DEFAULT NULL COMMENT '当日收盘价',
  `open` double DEFAULT NULL COMMENT '当日开盘价',
  `high` double DEFAULT NULL COMMENT '当日最高价',
  `low` double DEFAULT NULL COMMENT '当日最低价',
  `pre_close` double DEFAULT NULL COMMENT '前一日收盘价',
  `change` double DEFAULT NULL COMMENT '当日涨跌额',
  `pct_change` double DEFAULT NULL COMMENT '当日涨跌幅(%)',
  `vol` double DEFAULT NULL COMMENT '成交量(手)',
  `amount` double DEFAULT NULL COMMENT '成交额(千元)',
  `adj_factor` double DEFAULT NULL COMMENT '复权因子',
  `open_hfq` double DEFAULT NULL COMMENT '后复权开盘价',
  `open_qfq` double DEFAULT NULL COMMENT '前复权开盘价',
  `close_hfq` double DEFAULT NULL COMMENT '后复权收盘价',
  `close_qfq` double DEFAULT NULL COMMENT '前复权收盘价',
  `high_hfq` double DEFAULT NULL COMMENT '后复权最高价',
  `high_qfq` double DEFAULT NULL COMMENT '前复权最高价',
  `low_hfq` double DEFAULT NULL COMMENT '后复权最低价',
  `low_qfq` double DEFAULT NULL COMMENT '前复权最低价',
  `pre_close_hfq` double DEFAULT NULL COMMENT '后复权前收盘价',
  `pre_close_qfq` double DEFAULT NULL COMMENT '前复权前收盘价',
  `macd_dif` double DEFAULT NULL COMMENT 'MACD-DIF',
  `macd_dea` double DEFAULT NULL COMMENT 'MACD-DEA',
  `macd` double DEFAULT NULL COMMENT 'MACD',
  `kdj_k` double DEFAULT NULL COMMENT 'KDJ-K',
  `kdj_d` double DEFAULT NULL COMMENT 'KDJ-D',
  `kdj_j` double DEFAULT NULL COMMENT 'KDJ-J',
  `rsi_6` double DEFAULT NULL COMMENT 'RSI-6',
  `rsi_12` double DEFAULT NULL COMMENT 'RSI-12',
  `rsi_24` double DEFAULT NULL COMMENT 'RSI-24',
  `boll_upper` double DEFAULT NULL COMMENT 'BOLL上轨',
  `boll_mid` double DEFAULT NULL COMMENT 'BOLL中轨',
  `boll_lower` double DEFAULT NULL COMMENT 'BOLL下轨',
  `cci` double DEFAULT NULL COMMENT 'CCI顺势指标',
  PRIMARY KEY (`ts_code`,`trade_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='股票每日技术面因子';
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- Table structure for table `stock_daily_t`
--

/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `stock_daily_t` (
  `id` int NOT NULL AUTO_INCREMENT COMMENT '主键ID',
  `ts_code` varchar(20) NOT NULL COMMENT '股票代码',
  `trade_date` varchar(8) NOT NULL COMMENT '交易日期',
  `open` float DEFAULT NULL COMMENT '开盘价',
  `high` float DEFAULT NULL COMMENT '最高价',
  `low` float DEFAULT NULL COMMENT '最低价',
  `close` float DEFAULT NULL COMMENT '收盘价',
  `pre_close` float DEFAULT NULL COMMENT '昨收价',
  `change` float DEFAULT NULL COMMENT '涨跌额',
  `pct_chg` float DEFAULT NULL COMMENT '涨跌幅',
  `vol` float DEFAULT NULL COMMENT '成交量',
  `amount` float DEFAULT NULL COMMENT '成交额',
  `created_at` timestamp NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `updated_at` timestamp NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  `turning_point` varchar(10) DEFAULT NULL COMMENT '波峰、波谷、波中',
  `is_buy` varchar(20) DEFAULT '未买' COMMENT '是否已买 未买/已买入',
  `ma5` float DEFAULT NULL,
  `ma30` float DEFAULT NULL,
  `qfq_adj_factor` float DEFAULT NULL,
  `short_strength_score` decimal(5,1) DEFAULT NULL COMMENT '短线强弱得分SSS(0-100,综合五维加权)',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_ts_date` (`ts_code`,`trade_date`),
  KEY `idx_ts_code` (`ts_code`),
  KEY `idx_trade_date` (`trade_date`)
) ENGINE=InnoDB AUTO_INCREMENT=44002795 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='股票日数据表';
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- Table structure for table `stock_dfcf_industry_t`
--

/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `stock_dfcf_industry_t` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `ts_code` varchar(16) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '股票代码(带后缀,如688213.SH)',
  `board_code` varchar(16) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '东财板块代码(BK开头)',
  `board_name` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '板块名称',
  `created_at` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `update_time` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_code_board` (`ts_code`,`board_code`),
  KEY `idx_board` (`board_code`)
) ENGINE=InnoDB AUTO_INCREMENT=90205 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='股票东财行业/板块分类表';
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- Table structure for table `stock_top10_sharehold_t`
--

/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `stock_top10_sharehold_t` (
  `ts_code` varchar(12) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '股票代码',
  `ann_date` varchar(8) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '公告日期',
  `end_date` varchar(8) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '报告期',
  `holder_scope` varchar(10) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'float' COMMENT '股东口径: total=十大股东, float=十大流通股东',
  `holder_name` varchar(200) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '股东名称',
  `hold_amount` decimal(20,4) DEFAULT NULL COMMENT '持有数量(股)',
  `hold_ratio` decimal(10,4) DEFAULT NULL COMMENT '占总股本比例(%)',
  `hold_float_ratio` decimal(10,4) DEFAULT NULL COMMENT '占流通股本比例(%)',
  `hold_change` decimal(20,4) DEFAULT NULL COMMENT '持有数量变动(股)',
  `holder_type` varchar(50) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '股东类型',
  `update_time` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',
  PRIMARY KEY (`ts_code`,`end_date`,`holder_scope`,`holder_name`),
  KEY `idx_end_date` (`end_date`),
  KEY `idx_ts_code` (`ts_code`),
  KEY `idx_scope` (`holder_scope`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='十大流通股东';
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- Table structure for table `stock_index_daily_t`
--

/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `stock_index_daily_t` (
  `ts_code` varchar(20) COLLATE utf8mb4_unicode_ci NOT NULL,
  `trade_date` varchar(8) COLLATE utf8mb4_unicode_ci NOT NULL,
  `close` float DEFAULT NULL,
  `open` float DEFAULT NULL,
  `high` float DEFAULT NULL,
  `low` float DEFAULT NULL,
  `pre_close` float DEFAULT NULL,
  `change` float DEFAULT NULL,
  `pct_chg` float DEFAULT NULL,
  `vol` float DEFAULT NULL,
  `amount` float DEFAULT NULL,
  `update_time` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',
  PRIMARY KEY (`ts_code`,`trade_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- Table structure for table `stock_index_future_daily_t`
--

/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `stock_index_future_daily_t` (
  `ts_code` varchar(20) COLLATE utf8mb4_unicode_ci NOT NULL,
  `trade_date` varchar(8) COLLATE utf8mb4_unicode_ci NOT NULL,
  `pre_close` float DEFAULT NULL,
  `pre_settle` float DEFAULT NULL,
  `open` float DEFAULT NULL,
  `high` float DEFAULT NULL,
  `low` float DEFAULT NULL,
  `close` float DEFAULT NULL,
  `settle` float DEFAULT NULL,
  `vol` float DEFAULT NULL,
  `amount` float DEFAULT NULL,
  `oi` float DEFAULT NULL,
  `oi_chg` float DEFAULT NULL,
  `update_time` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',
  PRIMARY KEY (`ts_code`,`trade_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- Table structure for table `stock_index_future_delta_t`
--

/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `stock_index_future_delta_t` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `trade_date` varchar(10) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '交易日期',
  `idx_fu_avg_before_fu_diff` decimal(10,2) DEFAULT NULL COMMENT '三大指数期前一日现差算术均值',
  `idx_fu_avg_fu_diff` decimal(10,2) DEFAULT NULL COMMENT '三大指数期现差当日算术均值',
  `idx_fu_avg_diff_delta` decimal(10,2) DEFAULT NULL COMMENT '三大指数期现差边际变化算术均值',
  `idx_nextdate_diff` decimal(10,2) DEFAULT NULL COMMENT '中证全指次日涨跌幅',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_ts_date` (`trade_date`)
) ENGINE=InnoDB AUTO_INCREMENT=431 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='指数期现差变化数据表';
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- Table structure for table `stock_info_t`
--

/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `stock_info_t` (
  `ts_code` varchar(15) COLLATE utf8mb4_unicode_ci NOT NULL,
  `stock_name` varchar(50) COLLATE utf8mb4_unicode_ci NOT NULL,
  `industry` varchar(50) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `area` varchar(30) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `total_share` decimal(20,6) DEFAULT NULL,
  `float_share` decimal(20,6) DEFAULT NULL,
  `total_mv` decimal(20,2) DEFAULT NULL,
  `circ_mv` decimal(20,2) DEFAULT NULL,
  `list_date` varchar(8) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `exchange` varchar(10) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `market` varchar(20) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `is_hs` varchar(5) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `update_time` datetime DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`ts_code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- Table structure for table `stock_line_t`
--

/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `stock_line_t` (
  `ts_code` varchar(20) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '股票代码',
  `resistance_levels` text COLLATE utf8mb4_unicode_ci COMMENT '压力位列表(JSON数组)',
  `support_levels` text COLLATE utf8mb4_unicode_ci COMMENT '支撑位列表(JSON数组)',
  `trend_lines` text COLLATE utf8mb4_unicode_ci COMMENT '趋势线列表(JSON数组，元素为{s:[日期,价格],e:[日期,价格]})',
  `update_time` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  `slope_lines` text COLLATE utf8mb4_unicode_ci COMMENT '均线斜率线(JSON: {"data":[{line_type,start_date,end_date,slope}]})',
  `forecast_lines` text COLLATE utf8mb4_unicode_ci,
  PRIMARY KEY (`ts_code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='股票K线手工标注线（压力/支撑/趋势）';
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- Table structure for table `stock_monitor_log_t`
--

/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `stock_monitor_log_t` (
  `id` bigint NOT NULL AUTO_INCREMENT COMMENT '主键ID',
  `rule_id` bigint NOT NULL COMMENT '关联规则ID(stock_monitor_rule_t.id)',
  `account` varchar(50) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT '' COMMENT '账号(冗余规则创建账号,便于按账号隔离查询)',
  `ts_code` varchar(20) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '股票代码',
  `stock_name` varchar(50) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '股票名称',
  `trade_date` varchar(8) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '满足预警条件的交易日(YYYYMMDD)',
  `rule_type` varchar(30) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '规则类型',
  `rule_content` varchar(200) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '预警条件（规则内容）',
  `trigger_detail` varchar(300) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '触发详情（当期行情与计算值）',
  `create_time` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `update_time` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_rule_date` (`rule_id`,`trade_date`),
  KEY `idx_trade_date` (`trade_date`),
  KEY `idx_ts_code` (`ts_code`),
  KEY `idx_account` (`account`)
) ENGINE=InnoDB AUTO_INCREMENT=13 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='股票监控预警日志表';
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- Table structure for table `stock_monitor_rule_t`
--

/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `stock_monitor_rule_t` (
  `id` bigint NOT NULL AUTO_INCREMENT COMMENT '主键ID',
  `ts_code` varchar(20) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '股票代码(带交易所后缀,如000400.SZ)',
  `stock_name` varchar(50) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '股票名称',
  `rule_type` varchar(30) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '规则类型：break_resistance=放量突破压力位/break_support=放量跌破支撑位/pct_change=涨跌幅异动/price_break=放量突破固定价格',
  `rule_content` varchar(200) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '规则内容（可读文本）',
  `rule_params` varchar(500) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '规则参数(JSON对象)',
  `start_date` date NOT NULL COMMENT '有效期开始日期',
  `end_date` date NOT NULL COMMENT '有效期结束日期',
  `created_by` varchar(50) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '创建账号',
  `create_time` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `update_time` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  PRIMARY KEY (`id`),
  KEY `idx_ts_code` (`ts_code`),
  KEY `idx_valid` (`start_date`,`end_date`),
  KEY `idx_created_by` (`created_by`)
) ENGINE=InnoDB AUTO_INCREMENT=41 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='股票监控预警规则表';
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- Table structure for table `strategy_backtest_result_t`
--

/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `strategy_backtest_result_t` (
  `id` int NOT NULL AUTO_INCREMENT COMMENT '主键ID',
  `strategy_name` varchar(128) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '策略名称',
  `strategy_file` varchar(100) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '对应策略py文件名',
  `start_date` varchar(8) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '回测起始日期YYYYMMDD',
  `end_date` varchar(8) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '回测结束日期YYYYMMDD',
  `ts_code` varchar(12) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '股票代码',
  `stock_name` varchar(50) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '股票名称',
  `trade_date` varchar(8) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '选股日期YYYYMMDD',
  `max_gain_10d` decimal(8,2) DEFAULT NULL COMMENT '10日最大涨幅(%)',
  `max_down_10d` decimal(8,2) DEFAULT NULL COMMENT '10日最大跌幅(%)',
  `max_gain_20d` decimal(8,2) DEFAULT NULL COMMENT '20日最大涨幅(%)',
  `max_down_20d` decimal(8,2) DEFAULT NULL COMMENT '20日最大跌幅(%)',
  `avg_gain_10d` decimal(8,2) DEFAULT NULL COMMENT '平均10日最大涨幅(%)',
  `avg_gain_20d` decimal(8,2) DEFAULT NULL COMMENT '平均20日最大涨幅(%)',
  `avg_down_10d` decimal(8,2) DEFAULT NULL COMMENT '平均10日最大跌幅(%)',
  `avg_down_20d` decimal(8,2) DEFAULT NULL COMMENT '平均20日最大跌幅(%)',
  `excess_sh` decimal(8,2) DEFAULT NULL COMMENT '相对上证指数超额收益(%)',
  `excess_sz` decimal(8,2) DEFAULT NULL COMMENT '相对创业板指超额收益(%)',
  `sharpe` decimal(10,2) DEFAULT NULL COMMENT '夏普比率(年化)',
  `sh_index_10d` decimal(8,2) DEFAULT NULL COMMENT '上证指数10日收益(%)',
  `sz_index_10d` decimal(8,2) DEFAULT NULL COMMENT '创业板指10日收益(%)',
  `total_stocks` int DEFAULT NULL COMMENT '选股总数',
  `valid_stocks` int DEFAULT NULL COMMENT '有效回测数',
  `total_dates` int DEFAULT NULL COMMENT '涉及交易日数',
  `run_time` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '回测执行时间',
  `update_time` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_run_stock` (`strategy_name`,`start_date`,`end_date`,`ts_code`,`trade_date`)
) ENGINE=InnoDB AUTO_INCREMENT=7888 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='策略回测结果表';
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- Table structure for table `strategy_result_analysis_t`
--

/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `strategy_result_analysis_t` (
  `id` int NOT NULL AUTO_INCREMENT,
  `strategy` varchar(100) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '策略名称',
  `avg_gain_10d` decimal(10,4) DEFAULT NULL COMMENT '10日算术平均涨幅(%)',
  `stock_count` int NOT NULL DEFAULT '0' COMMENT '样本股票数',
  `latest_trade_date` varchar(8) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '最新选入交易日',
  `update_time` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_strategy` (`strategy`)
) ENGINE=InnoDB AUTO_INCREMENT=321 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='策略结果分析统计表';
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- Table structure for table `strategy_selected_stock_daily_t`
--

/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `strategy_selected_stock_daily_t` (
  `ts_code` varchar(12) NOT NULL COMMENT '股票代码',
  `stock_name` varchar(50) DEFAULT NULL COMMENT '股票名称(来自stock_info_t，可空)',
  `selected_date` varchar(8) NOT NULL COMMENT '入选日期(股票被策略选中并写入表的日期)',
  `compute_date` varchar(8) DEFAULT NULL COMMENT '结果回填日期(回填10日涨跌幅和同期指数涨幅指标的日期)',
  `strategy` varchar(128) NOT NULL COMMENT '选股策略，多个用逗号分隔(如2wave_daily,2wave_w23)',
  `selected` tinyint NOT NULL DEFAULT '1' COMMENT '是否被选中(0:否,1:是)，任一策略选中即为1',
  `similarity` float DEFAULT NULL COMMENT '相似度(相似选股策略的相似度因子，非相似策略为空)',
  `industry` json DEFAULT NULL COMMENT '行业分类(字符串数组，如 ["半导体"])',
  `template_stock_name` varchar(50) DEFAULT NULL COMMENT '模版股票名称(以股选股策略的目标股票名称)',
  `max_gain_10d` float DEFAULT NULL COMMENT '10个交易日中最大涨幅(%,T+1~T+10最高close/T日close)',
  `max_down_10d` float DEFAULT NULL COMMENT '10个交易日中最大跌幅(%,T+1~T+10最低close/T日close)',
  `max_down_20d` float DEFAULT NULL COMMENT '20个交易日中最大跌幅(%,T+1~T+20最低close/T日close)',
  `max_gain_20d` float DEFAULT NULL COMMENT '20个交易日中最大涨幅(%,T+1~T+20最高close/T日close)',
  `sse_index_same_inc` decimal(8,2) DEFAULT NULL COMMENT '同期上证指数涨幅',
  `chinext_index_same_inc` decimal(8,2) DEFAULT NULL COMMENT '同期创业板指数涨幅',
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `updated_at` datetime DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  PRIMARY KEY (`ts_code`,`selected_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='每日选股结果记录表(便于回测)';
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- Table structure for table `task_run_log_t`
--

/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `task_run_log_t` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `source` varchar(20) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'cron' COMMENT '任务来源(cron例行定时/manual例行页手动/strategy选股策略手动)',
  `biz_date` varchar(8) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '业务目标日YYYYMMDD(选股策略手动提交的目标交易日)',
  `run_id` varchar(60) COLLATE utf8mb4_unicode_ci NOT NULL,
  `run_date` date NOT NULL COMMENT '运行日期',
  `batch_phase` varchar(30) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '批次阶段(数据更新/选股分析与报告)',
  `step` varchar(10) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '步骤序号(如 2/18)',
  `script_name` varchar(100) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '任务脚本名(如 update_stock_daily.py)',
  `task_name` varchar(100) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '任务名称(如 指数日交易数据)',
  `status` varchar(20) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'pending' COMMENT '任务状态(success/failed/running/pending)',
  `start_time` datetime DEFAULT NULL COMMENT '任务开始时间',
  `end_time` datetime DEFAULT NULL COMMENT '任务结束时间',
  `duration_sec` decimal(10,1) DEFAULT NULL COMMENT '运行耗时(秒)',
  `detail_log` varchar(200) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '明细日志文件名(cron_logs内)',
  `batch_status` varchar(20) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '批次整体状态(success/failed/running)',
  `batch_start` datetime DEFAULT NULL COMMENT '批次开始时间',
  `batch_end` datetime DEFAULT NULL COMMENT '批次结束时间',
  `batch_duration_sec` decimal(10,1) DEFAULT NULL COMMENT '批次总耗时(秒)',
  `total_tasks` int DEFAULT NULL COMMENT '批次任务总数',
  `success_tasks` int DEFAULT NULL COMMENT '批次成功数',
  `failed_tasks` int DEFAULT NULL COMMENT '批次失败数',
  `created_at` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '记录创建时间',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_run_script` (`run_id`,`script_name`),
  KEY `idx_run_date` (`run_date`),
  KEY `idx_script` (`script_name`),
  KEY `idx_source` (`source`)
) ENGINE=InnoDB AUTO_INCREMENT=43273 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='任务运行监控表(每日定时任务执行记录)';
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- Table structure for table `user_account_t`
--

/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `user_account_t` (
  `account` varchar(50) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '账户',
  `float_yu_e` decimal(20,2) DEFAULT NULL,
  `available_yu_e` decimal(18,2) NOT NULL DEFAULT '0.00' COMMENT '可用余额',
  PRIMARY KEY (`account`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='用户账户余额表';
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- 初始化 admin 账户余额（初始本金 1,000,000；运行时其他账号首次访问会自动创建）
--
INSERT IGNORE INTO `user_account_t` (`account`, `float_yu_e`, `available_yu_e`) VALUES ('admin', 1000000.00, 1000000.00);

--
-- Table structure for table `user_login_t`
--

/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `user_login_t` (
  `id` int NOT NULL AUTO_INCREMENT COMMENT '主键ID',
  `account` varchar(50) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '账号',
  `password` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '密码(SHA256)',
  `login_status` tinyint NOT NULL DEFAULT '0' COMMENT '登录状态: 0=离线 1=在线',
  `login_time` datetime DEFAULT NULL COMMENT '最近登录时间',
  `logout_time` datetime DEFAULT NULL COMMENT '最近登出时间',
  `valid_from_date` date DEFAULT NULL COMMENT '账号有效期开始日期',
  `create_time` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `update_time` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_account` (`account`)
) ENGINE=InnoDB AUTO_INCREMENT=3 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='用户登录信息表';
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- 初始化账号 admin / 123（密码按 SHA256 加密存储）
--
INSERT IGNORE INTO `user_login_t` (`account`, `password`, `login_status`) VALUES ('admin', 'a665a45920422f9d417e4867efdc4fb8a04a1f3fff1fa07e998e86f7f7a27ae3', 1);

--
-- Table structure for table `user_stock_trade_t`
--

/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `user_stock_trade_t` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '主键',
  `account` varchar(50) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '账号',
  `ts_code` varchar(20) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '股票代码',
  `stock_name` varchar(50) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '股票名称',
  `trade_date` date NOT NULL COMMENT '交易日',
  `price` decimal(12,3) NOT NULL COMMENT '成交价格（元）',
  `volume` int NOT NULL COMMENT '成交数量（股）',
  `trade_type` varchar(10) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '交易类型：买入/卖出',
  `update_time` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  PRIMARY KEY (`id`),
  KEY `idx_account_code_date` (`account`,`ts_code`,`trade_date`),
  KEY `idx_code_date_type` (`ts_code`,`trade_date`,`trade_type`)
) ENGINE=InnoDB AUTO_INCREMENT=44 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='用户股票买卖记录';
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- Table structure for table `stock_sharehold_num_t`
--

/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `stock_sharehold_num_t` (
  `ts_code` varchar(20) NOT NULL COMMENT '股票代码',
  `ann_date` varchar(8) DEFAULT NULL COMMENT '公告日期',
  `end_date` varchar(8) NOT NULL COMMENT '报告期/统计截止日',
  `holder_num` bigint DEFAULT NULL COMMENT '股东人数',
  `update_time` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',
  PRIMARY KEY (`ts_code`,`end_date`),
  KEY `idx_end_date` (`end_date`),
  KEY `idx_ts_code` (`ts_code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='股东人数';
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- Table structure for table `public_fund_basic_t`
--

/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `public_fund_basic_t` (
  `ts_code` varchar(12) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '基金代码',
  `name` varchar(80) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '基金简称',
  `management` varchar(80) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '基金管理人',
  `custodian` varchar(80) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '基金托管人',
  `fund_type` varchar(20) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '基金类型(股票型/混合型/债券型等)',
  `invest_type` varchar(30) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '投资类型',
  `found_date` varchar(8) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '成立日期',
  `list_date` varchar(8) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '上市日期',
  `delist_date` varchar(8) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '退市日期',
  `issue_amount` decimal(20,4) DEFAULT NULL COMMENT '发行份额(亿份)',
  `m_fee` decimal(8,3) DEFAULT NULL COMMENT '管理费率(%)',
  `c_fee` decimal(8,3) DEFAULT NULL COMMENT '托管费率(%)',
  `benchmark` varchar(500) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '业绩比较基准',
  `status` varchar(4) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '状态: L存续 D摘牌',
  `market` varchar(4) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '市场: O场外 E场内',
  `update_time` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',
  PRIMARY KEY (`ts_code`),
  KEY `idx_management` (`management`),
  KEY `idx_fund_type` (`fund_type`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='公募基金基础信息';
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- Table structure for table `public_fund_stock_t`
--

/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `public_fund_stock_t` (
  `fund_code` varchar(12) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '基金代码(ts_code)',
  `end_date` varchar(8) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '报告期(截止日期)',
  `symbol` varchar(12) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '股票代码',
  `ann_date` varchar(8) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '公告日期',
  `mkv` decimal(20,2) DEFAULT NULL COMMENT '持有股票市值(元)',
  `amount` decimal(20,2) DEFAULT NULL COMMENT '持有股票数量(股)',
  `stk_mkv_ratio` decimal(16,4) DEFAULT NULL COMMENT '占基金股票市值比(%)',
  `stk_float_ratio` decimal(10,4) DEFAULT NULL COMMENT '占股票流通股本比例(%)',
  `update_time` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',
  PRIMARY KEY (`fund_code`,`end_date`,`symbol`),
  KEY `idx_end_date` (`end_date`),
  KEY `idx_symbol_end` (`symbol`,`end_date`),
  KEY `idx_end_symbol` (`end_date`,`symbol`,`mkv`,`stk_float_ratio`),
  KEY `idx_end_fund` (`end_date`,`fund_code`,`mkv`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='公募基金股票持仓明细';
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- Table structure for table `public_fund_share_t`
--

/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `public_fund_share_t` (
  `ts_code` varchar(12) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '基金代码',
  `trade_date` varchar(8) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '交易(变动)日期',
  `fd_share` decimal(24,4) DEFAULT NULL COMMENT '基金份额(万份)',
  `fund_type` varchar(20) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '基金类型(接口返回，场外多为空)',
  `market` varchar(4) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '市场: O场外 SH上交所 SZ深交所',
  `update_time` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',
  PRIMARY KEY (`ts_code`,`trade_date`),
  KEY `idx_trade_date` (`trade_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='基金规模(份额)';
/*!40101 SET character_set_client = @saved_cs_client */;

/*!40103 SET TIME_ZONE=@OLD_TIME_ZONE */;

/*!40101 SET SQL_MODE=@OLD_SQL_MODE */;
/*!40014 SET FOREIGN_KEY_CHECKS=@OLD_FOREIGN_KEY_CHECKS */;
/*!40014 SET UNIQUE_CHECKS=@OLD_UNIQUE_CHECKS */;
/*!40101 SET CHARACTER_SET_CLIENT=@OLD_CHARACTER_SET_CLIENT */;
/*!40101 SET CHARACTER_SET_RESULTS=@OLD_CHARACTER_SET_RESULTS */;
/*!40101 SET COLLATION_CONNECTION=@OLD_COLLATION_CONNECTION */;
/*!40111 SET SQL_NOTES=@OLD_SQL_NOTES */;

-- Dump completed on 2026-12-09 23:29:25

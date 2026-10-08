import sqlite3
import json
import os
import logging
from typing import List, Dict, Any, Optional

logger = logging.getLogger("OrderMonitor.AppDB")

DB_FILE = "monitor_app.db"

def get_db():
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    """初始化 SQLite 系统数据库表并预置用户上传的4个SQL场景"""
    conn = get_db()
    cursor = conn.cursor()

    # 1. 场景配置表
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS scenarios (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT UNIQUE NOT NULL,
        description TEXT,
        sql_text TEXT NOT NULL,
        enabled INTEGER DEFAULT 1,
        send_mode TEXT DEFAULT 'batch',
        order_key_field TEXT DEFAULT '订单号',
        actions_json TEXT NOT NULL,
        data_source TEXT DEFAULT 'mysql',
        api_config_json TEXT,
        manual_orders_text TEXT,
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
    )
    """)
    # 动态尝试补全 send_mode 列 (兼容旧数据库)
    try:
        cursor.execute("ALTER TABLE scenarios ADD COLUMN send_mode TEXT DEFAULT 'batch'")
    except Exception:
        pass
    try:
        cursor.execute("ALTER TABLE scenarios ADD COLUMN data_source TEXT DEFAULT 'mysql'")
    except Exception:
        pass
    try:
        cursor.execute("ALTER TABLE scenarios ADD COLUMN api_config_json TEXT")
    except Exception:
        pass
    try:
        cursor.execute("ALTER TABLE scenarios ADD COLUMN manual_orders_text TEXT")
    except Exception:
        pass
    try:
        cursor.execute("ALTER TABLE scenarios ADD COLUMN last_incremental_time TEXT")
    except Exception:
        pass
    try:
        cursor.execute("ALTER TABLE scenarios ADD COLUMN cron_expr TEXT DEFAULT ''")
    except Exception:
        pass
    try:
        cursor.execute("ALTER TABLE scenarios ADD COLUMN stock_threshold INTEGER DEFAULT 10")
    except Exception:
        pass
    try:
        cursor.execute("ALTER TABLE scenarios ADD COLUMN target_warehouses TEXT DEFAULT ''")
    except Exception:
        pass
    try:
        cursor.execute("ALTER TABLE scenarios ADD COLUMN dedup_mode TEXT DEFAULT 'water_level'")
    except Exception:
        pass
    try:
        cursor.execute("ALTER TABLE scenarios ADD COLUMN datasource_id INTEGER DEFAULT 0")
    except Exception:
        pass

    # 5. 水位状态追踪表 (用于库存预警动态锁定/解锁)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS stock_water_level_state (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        scenario_name TEXT NOT NULL,
        stock_key TEXT NOT NULL,
        warehouse_id TEXT,
        warehouse_name TEXT,
        stock_sku TEXT,
        is_alerted INTEGER DEFAULT 0,
        last_stock INTEGER DEFAULT 0,
        mute_alert INTEGER DEFAULT 0,
        updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(scenario_name, stock_key)
    )
    """)
    try:
        cursor.execute("ALTER TABLE stock_water_level_state ADD COLUMN warehouse_name TEXT")
    except Exception:
        pass
    try:
        cursor.execute("ALTER TABLE stock_water_level_state ADD COLUMN mute_alert INTEGER DEFAULT 0")
    except Exception:
        pass

    # 2. 全局配置表 (存 MySQL 链接配置与系统设置)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS sys_configs (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """)

    # 3. 运行日志表
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS execution_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        scenario_name TEXT NOT NULL,
        order_key TEXT NOT NULL,
        status TEXT NOT NULL,
        action_type TEXT,
        detail TEXT,
        executed_at DATETIME DEFAULT (datetime('now', 'localtime'))
    )
    """)

    # 4. 店铺与责任人/飞书绑定映射表
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS shop_user_mappings (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        shop_name TEXT UNIQUE NOT NULL,
        user_name TEXT NOT NULL,
        feishu_user_id TEXT NOT NULL,
        id_type TEXT DEFAULT 'open_id', -- 标识类型：open_id, user_id, union_id, mobile, email
        updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
    )
    """)

    # 6. 物理仓与逻辑仓映射表 (用于虚拟仓库存合并汇总计算)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS physical_warehouse_mappings (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        physical_name TEXT NOT NULL,
        logical_warehouses TEXT NOT NULL,
        scenario_name TEXT DEFAULT '',
        remark TEXT DEFAULT '',
        status INTEGER DEFAULT 1, -- 1: 启用, 0: 禁用
        updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
    )
    """)

    # 兼容性迁移：检查并为 physical_warehouse_mappings 添加 status 字段
    cursor.execute("PRAGMA table_info(physical_warehouse_mappings)")
    cols = [col[1] for col in cursor.fetchall()]
    if "status" not in cols:
        cursor.execute("ALTER TABLE physical_warehouse_mappings ADD COLUMN status INTEGER DEFAULT 1")

    # 7. 历史防重归档记录表
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS archived_dedup_records (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        scenario_name TEXT NOT NULL,
        order_key TEXT NOT NULL,
        shop_name TEXT DEFAULT '',
        user_name TEXT DEFAULT '',
        order_created_at TEXT DEFAULT '',
        record_time TEXT DEFAULT '',
        archived_at DATETIME DEFAULT (datetime('now', 'localtime'))
    )
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_archived_dedup_scenario ON archived_dedup_records(scenario_name)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_archived_dedup_order_key ON archived_dedup_records(order_key)")

    # 8. MySQL 多数据源管理表
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS mysql_datasources (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        host TEXT NOT NULL,
        port INTEGER DEFAULT 3306,
        user TEXT NOT NULL,
        password TEXT NOT NULL,
        database TEXT NOT NULL,
        charset TEXT DEFAULT 'utf8mb4',
        is_default INTEGER DEFAULT 0,
        remark TEXT DEFAULT '',
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
    )
    """)

    # 初始默认 MySQL 配置
    default_mysql = {
        "host": "127.0.0.1",
        "port": 3306,
        "user": "root",
        "password": "password",
        "database": "data_analysis",
        "charset": "utf8mb4"
    }
    cursor.execute("INSERT OR IGNORE INTO sys_configs (key, value) VALUES ('mysql_config', ?)", (json.dumps(default_mysql),))
    cursor.execute("INSERT OR IGNORE INTO sys_configs (key, value) VALUES ('interval_seconds', '60')")

    # 自动迁移旧版全局 MySQL 配置到 mysql_datasources 数据源表中 (若当前无数据源)
    cursor.execute("SELECT COUNT(*) FROM mysql_datasources")
    ds_count = cursor.fetchone()[0]
    if ds_count == 0:
        cursor.execute("SELECT value FROM sys_configs WHERE key = 'mysql_config'")
        cfg_row = cursor.fetchone()
        cfg_obj = json.loads(cfg_row['value']) if cfg_row and cfg_row['value'] else default_mysql
        cursor.execute("""
            INSERT INTO mysql_datasources (name, host, port, user, password, database, charset, is_default, remark)
            VALUES (?, ?, ?, ?, ?, ?, ?, 1, '系统默认数据源')
        """, (
            "默认数据源",
            cfg_obj.get("host", "127.0.0.1"),
            int(cfg_obj.get("port", 3306)),
            cfg_obj.get("user", "root"),
            cfg_obj.get("password", ""),
            cfg_obj.get("database", "data_analysis"),
            cfg_obj.get("charset", "utf8mb4")
        ))

    # 尝试自动探测本机局域网 IP
    try:
        import socket
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(('8.8.8.8', 80))
        local_ip = s.getsockname()[0]
        s.close()
    except Exception:
        local_ip = "127.0.0.1"

    cursor.execute("INSERT OR IGNORE INTO sys_configs (key, value) VALUES ('server_base_url', ?)", (f"http://{local_ip}:8000",))

    # 预置用户提供的 4 个 SQL 监控场景
    preload_scenarios = [
        {
            "name": "撤销退款申请",
            "description": "监控买家撤销退款/作废后仍处于平台未处理的订单",
            "order_key_field": "订单号",
            "sql_text": """select  platformOrderId as '订单号',
 moh.salesRecordNumber as  '平台交易号',
 moh.shopName  as '店铺名称',
 moh.myLogisticsChannelName  as '发货仓',
 moh.myLogisticsName  as '发货方式',
 moh.platformId as  '来源平台',
platformOrderStatus as '平台订单状态',
moh.orderStatus as  '订单状态 2.配货中 3.已发货 4.已完成 5.已作废',
moh.canSend as  '待审核订单 1.否 2.是',
moh.orderType  as '标签',
moh.is_sample_order as '是否样品订单【1：是 2：否】',
moh.codFlag as 'cod',
 moh.beforeStatus as '作废前订单状态',
 moh.isTuotou as '妥投标识 1：平台妥投  11：人工妥投 2：非妥投 3：部分妥投',
 moh.isImmediately as '0,发货后扣库存【1:扣 2：不扣】',
 moh.isForecast as '预报标识【1：预报成功  2：预报失败】 - 有值时出现',
 moh.is_preorder as '预售订单【1：是 2：否】',
 moh.otto_refund_order_number as 'Otto退货订单号',
 moh.platformFulfillmentStatus as 'FulfilledByAmazon-平台履约状态',
 moh.exceptionReasonId as '异常原因ID',
 moh.abnormalType as '异常类型已发货异常分类',
moh.trackNumber as '运单号',
moh.isNewOrder as '是否待处理订单 1:待处理 2:配货中',
moh.paidTime as  '订单付款时间',
moh.hasGoods as  '缺货订单 0 正在计算是否缺货 、 1有货、2缺货、3 已补货',
moh.isForecast as '预报标识【1：预报成功  2：预报失败】',
moh.isSyncLogisticsDescr as  '交运结果描述',
case when  moh.isSyncLogisticsDescr  like '%收件人地址该物流产品不支持%' then '地址异常'
when  moh.isSyncLogisticsDescr  like '%订单收件地址不在产品可发地区范围内%' then '地址异常'
when  moh.isSyncLogisticsDescr  like '%收件人街道地址不能超%' then '地址异常'
when  moh.isSyncLogisticsDescr  like '%还未与海外仓商品关联%' then '商品异常'
when  moh.isSyncLogisticsDescr  like "%Documents couldn't be printed after the package has been pickup%" then '包裹已取件'
when  moh.isSyncLogisticsDescr  like '%API返回异常%' then '网络异常'
when  moh.isSyncLogisticsDescr  like "%Undefined index: data%" then '店铺未授权'
when  moh.isSyncLogisticsDescr  like '%PENDING%' then 'PENDING'
when  moh.isSyncLogisticsDescr  like '%退货完成%' then '退货完成'
when  moh.isSyncLogisticsDescr  like '%ShareLock%' then '进程死锁'
when  moh.isSyncLogisticsDescr  like '%订单重复%' then '订单重复'
when  moh.isSyncLogisticsDescr  like '%库存不足%' then '库存不足'
when  moh.isSyncLogisticsDescr  like '%Order account is invalid%' then '订单账户无效'
when  moh.isSyncLogisticsDescr  like '%数据异常%' then '数据异常'
when  moh.isSyncLogisticsDescr  like '%inventory not enough%' then '库存不足'
when  moh.isSyncLogisticsDescr  like '%无法重复交运%' then '重复交运'
when  moh.isSyncLogisticsDescr  like '%out of stock%' then '库存不足'
when  moh.isSyncLogisticsDescr  like '%触发自动拦截海外仓订单%' then '触发自动拦截海外仓订单'
when  moh.isSyncLogisticsDescr  like '%邮编错误%' then '邮编错误'
when  moh.isSyncLogisticsDescr  like '%deadlock%' then '进程死锁'
when  moh.isSyncLogisticsDescr  like '%Package does not exis%' then '包不存在'
when  moh.isSyncLogisticsDescr  like '%平台接口超30分钟没有返回运单号%' then '接口返回超时'
when  moh.isSyncLogisticsDescr  like '%Failed to assign a warehouse with sufficient stock%' then '库存不足'
end as '交运异常类型',
 moh.isSyncLogistics as  '交运状态：0未调用; 1 开始调用;2 正在调用;3 交运成功;98 交运失败;99 验证失败',
 moh.isSyncPlatform as  '是否同步到电商平台 1未同步 2等待交运 6不需要同步 7同步失败 9同步成功',
  moh.isSyncPlatformDescr as  '同步结果',
  moh.fbaFlag as  '是否平台发货订单 1.非 2.是',
  moh.isWms as  '1.wms 2.非wms',
  moh.isReturned as  '1.退货 2.非退货',
  moh.isRefund as  '1.退款 2.非退款',
  moh.isUnion as  '1.合并订单 2.非合并订单',
  moh.isSplit as  '1.拆分订单 2.非拆分订单',
  moh.isResend as  '1.重发订单 2.非重发订单',
  moh.shippingservice as '买家自选物流',
  moh.cancelHwcOrder as '海外仓拦截状态'
from data_analysis.mb_order_header moh  
where moh.paidTime >='2026-01-01' and  moh.platformOrderStatus  in ('PROCESSED') and   moh.isForecast=1 
and  moh.orderStatus  not in ('3','5')""",
            "actions": [
                {
                    "type": "feishu",
                    "webhook_url": "",
                    "title": "⚠️ 撤销退款申请订单监控提醒",
                    "template": "订单号：{订单号}\n店铺：{店铺名称}\n责任人：<at user_id=\"{feishu_user_id}\">{责任人}</at>\n发货仓：{发货仓}\n付款时间：{订单付款时间}"
                }
            ]
        },
        {
            "name": "交易异常交运失败",
            "description": "监控交运状态失败(98/99)且未取消发货的交易异常订单",
            "order_key_field": "订单号",
            "sql_text": """select  platformOrderId as '订单号',
 moh.salesRecordNumber as  '平台交易号',
 moh.shopName  as '店铺名称',
 moh.myLogisticsChannelName  as '发货仓',
 moh.myLogisticsName  as '发货方式',
 moh.platformId as  '来源平台',
platformOrderStatus as '平台订单状态',
moh.orderStatus as  '订单状态 2.配货中 3.已发货 4.已完成 5.已作废',
moh.canSend as  '待审核订单 1.否 2.是',
moh.trackNumber as '运单号',
moh.paidTime as  '订单付款时间',
moh.isSyncLogisticsDescr as  '交运结果描述',
case when  moh.isSyncLogisticsDescr  like '%收件人地址该物流产品不支持%' then '地址异常'
when  moh.isSyncLogisticsDescr  like '%订单收件地址不在产品可发地区范围内%' then '地址异常'
when  moh.isSyncLogisticsDescr  like '%还未与海外仓商品关联%' then '商品异常'
when  moh.isSyncLogisticsDescr  like '%API返回异常%' then '网络异常'
when  moh.isSyncLogisticsDescr  like '%库存不足%' then '库存不足'
when  moh.isSyncLogisticsDescr  like '%邮编错误%' then '邮编错误'
end as '交运异常类型',
 moh.isSyncLogistics as  '交运状态：0未调用; 1 开始调用;2 正在调用;3 交运成功;98 交运失败;99 验证失败'
from data_analysis.mb_order_header moh 
where moh.isSyncLogistics in (98,99) and  moh.paidTime >='2026-01-01' and  moh.platformOrderStatus not in ('CANCELLED','refunded','canceled')
and  moh.orderStatus  not in ('3','5')""",
            "actions": [
                {
                    "type": "feishu",
                    "webhook_url": "",
                    "title": "🚨 交运失败订单告警",
                    "template": "订单号：{订单号}\n店铺：{店铺名称}\n责任人：<at user_id=\"{feishu_user_id}\">{责任人}</at>\n异常类型：{交运异常类型}\n交运描述：{交运结果描述}"
                }
            ]
        },
        {
            "name": "平台未出库退款监控",
            "description": "监控平台已取消/退款但本地订单已处于已发货预报状态的退款单",
            "order_key_field": "订单号",
            "sql_text": """select  platformOrderId as '订单号',
 moh.salesRecordNumber as  '平台交易号',
 moh.shopName  as '店铺名称',
 moh.myLogisticsChannelName  as '发货仓',
 moh.myLogisticsName  as '发货方式',
 platformOrderStatus as '平台订单状态',
 moh.orderStatus as  '订单状态 2.配货中 3.已发货 4.已完成 5.已作废',
 moh.trackNumber as '运单号',
 moh.paidTime as  '订单付款时间'
from data_analysis.mb_order_header moh 
where moh.paidTime >='2026-01-01' and moh.platformOrderStatus in ('CANCELLED','refunded','canceled') and moh.orderStatus=3 and  moh.isForecast=1
and moh.isReturned =2""",
            "actions": [
                {
                    "type": "feishu",
                    "webhook_url": "",
                    "title": "🛑 平台退款未出库紧急告警",
                    "template": "订单号：{订单号}\n店铺：{店铺名称}\n责任人：<at user_id=\"{feishu_user_id}\">{责任人}</at>\n平台状态：{平台订单状态}\n运单号：{运单号}"
                }
            ]
        },
        {
            "name": "预报失败监控",
            "description": "监控交运或仓储预报标识为失败(isForecast=2)的异常订单",
            "order_key_field": "订单号",
            "sql_text": """select  platformOrderId as '订单号',
 moh.salesRecordNumber as  '平台交易号',
 moh.shopName  as '店铺名称',
 moh.myLogisticsChannelName  as '发货仓',
 moh.myLogisticsName  as '发货方式',
 platformOrderStatus as '平台订单状态',
 moh.orderStatus as  '订单状态 2.配货中 3.已发货 4.已完成 5.已作废',
 moh.paidTime as  '订单付款时间',
 moh.isForecast as '预报标识【1：预报成功  2：预报失败】'
from data_analysis.mb_order_header moh 
where moh.isForecast=2 and  moh.paidTime >='2026-01-01' and  moh.platformOrderStatus not in ('CANCELLED','refunded','canceled')
and  moh.orderStatus  not in ('3','5')""",
            "actions": [
                {
                    "type": "feishu",
                    "webhook_url": "",
                    "title": "⚠️ 仓储交运预报失败提醒",
                    "template": "订单号：{订单号}\n店铺：{店铺名称}\n责任人：<at user_id=\"{feishu_user_id}\">{责任人}</at>\n发货仓：{发货仓}\n付款时间：{订单付款时间}"
                }
            ]
        }
    ]

    for item in preload_scenarios:
        cursor.execute("SELECT id FROM scenarios WHERE name = ?", (item["name"],))
        if not cursor.fetchone():
            cursor.execute("""
            INSERT INTO scenarios (name, description, order_key_field, sql_text, actions_json, enabled)
            VALUES (?, ?, ?, ?, ?, 1)
            """, (item["name"], item["description"], item["order_key_field"], item["sql_text"], json.dumps(item["actions"])))

    conn.commit()
    conn.close()
    logger.info("SQLite 系统数据库初始化完成。")

if __name__ == "__main__":
    init_db()

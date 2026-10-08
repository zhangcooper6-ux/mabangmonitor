import json
import time
import datetime
import threading
import logging
from typing import List, Dict, Any, Optional
from fastapi import FastAPI, HTTPException, BackgroundTasks
from fastapi.staticfiles import StaticFiles
from fastapi.responses import HTMLResponse, FileResponse, JSONResponse
from pydantic import BaseModel
import urllib.parse

from app_db import get_db, init_db
from db_manager import DBManager
from monitor_engine import OrderMonitorEngine
from mabang_auth import fetch_mabang_api, fetch_mabang_api_paginated

logging.basicConfig(level=logging.INFO, format='%(asctime)s [%(levelname)s] %(name)s - %(message)s')
logger = logging.getLogger("OrderMonitor.API")

# 初始化后端 SQLite 数据库
init_db()

app = FastAPI(title="订单异常与状态监控平台", version="2.1.0")

engine = OrderMonitorEngine()

# Pydantic 校验模型
class MySQLConfigModel(BaseModel):
    host: str
    port: int = 3306
    user: str
    password: str
    database: str
    charset: str = "utf8mb4"

class MySQLDatasourceModel(BaseModel):
    id: Optional[int] = None
    name: str
    host: str
    port: int = 3306
    user: str
    password: str
    database: str
    charset: str = "utf8mb4"
    is_default: Optional[int] = 0
    remark: Optional[str] = ""

class ScenarioModel(BaseModel):
    id: Optional[int] = None
    name: str
    description: Optional[str] = ""
    sql_text: Optional[str] = ""
    enabled: int = 1
    send_mode: str = "batch"
    order_key_field: str = "订单号"
    stock_threshold: Optional[int] = 10
    target_warehouses: Optional[str] = ""
    dedup_mode: Optional[str] = "water_level"
    actions: List[Dict[str, Any]]
    data_source: str = "mysql"
    datasource_id: Optional[int] = 0
    api_config_json: Optional[str] = ""
    manual_orders_text: Optional[str] = ""
    last_incremental_time: Optional[str] = None
    cron_expr: Optional[str] = ""

class ShopUserMappingModel(BaseModel):
    id: Optional[int] = None
    shop_name: str
    user_name: str
    feishu_user_id: str
    id_type: str = "open_id"

class TestSQLModel(BaseModel):
    sql_text: str
    datasource_id: Optional[int] = None

class TestAPIModel(BaseModel):
    url: str
    method: str = "GET"
    headers: Optional[str] = ""
    body: Optional[str] = ""
    data_path: Optional[str] = ""
    auth_type: Optional[str] = "none"
    appkey: Optional[str] = ""
    secret: Optional[str] = ""
    api_name: Optional[str] = ""
    version: Optional[str] = "1"
    incremental_field: Optional[str] = ""
    incremental_fmt: Optional[str] = ""
    last_incremental_time: Optional[str] = ""
    page_size: Optional[int] = None
    max_pages: Optional[int] = 1

class TestManualModel(BaseModel):
    text: str

# ----------------- 店铺与责任人/飞书绑定 API -----------------

@app.get("/api/mappings/shops")
def list_shop_mappings():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM shop_user_mappings ORDER BY id DESC")
    rows = [dict(r) for r in cursor.fetchall()]
    conn.close()
    return rows

@app.post("/api/mappings/shops")
def create_shop_mapping(item: ShopUserMappingModel):
    conn = get_db()
    cursor = conn.cursor()
    try:
        cursor.execute("""
        INSERT INTO shop_user_mappings (shop_name, user_name, feishu_user_id, id_type)
        VALUES (?, ?, ?, ?)
        """, (item.shop_name.strip(), item.user_name.strip(), item.feishu_user_id.strip(), item.id_type))
        conn.commit()
        m_id = cursor.lastrowid
        conn.close()
        return {"status": "ok", "id": m_id, "message": "添加店铺责任人成功"}
    except Exception as e:
        conn.close()
        raise HTTPException(status_code=400, detail=f"保存失败，店铺名称可能已存在: {e}")

@app.put("/api/mappings/shops/{m_id}")
def update_shop_mapping(m_id: int, item: ShopUserMappingModel):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("""
    UPDATE shop_user_mappings
    SET shop_name = ?, user_name = ?, feishu_user_id = ?, id_type = ?, updated_at = CURRENT_TIMESTAMP
    WHERE id = ?
    """, (item.shop_name.strip(), item.user_name.strip(), item.feishu_user_id.strip(), item.id_type, m_id))
    conn.commit()
    conn.close()
    return {"status": "ok", "message": "店铺责任人更新成功"}

@app.delete("/api/mappings/shops/{m_id}")
def delete_shop_mapping(m_id: int):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM shop_user_mappings WHERE id = ?", (m_id,))
    conn.commit()
    conn.close()
    return {"status": "ok", "message": "成功删除店铺责任人关联"}

# ----------------- 数据库配置与多数据源管理 API -----------------

@app.get("/api/config/mysql")
def get_mysql_config():
    return DBManager.get_mysql_config()

@app.post("/api/config/mysql")
def update_mysql_config(config: MySQLConfigModel):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("UPDATE sys_configs SET value = ? WHERE key = 'mysql_config'", (json.dumps(config.dict()),))
    # 同步更新默认数据源
    cursor.execute("""
        UPDATE mysql_datasources
        SET host = ?, port = ?, user = ?, password = ?, database = ?, charset = ?, updated_at = CURRENT_TIMESTAMP
        WHERE is_default = 1
    """, (config.host.strip(), config.port, config.user.strip(), config.password, config.database.strip(), config.charset or 'utf8mb4'))
    conn.commit()
    conn.close()
    return {"status": "ok", "message": "MySQL 连接配置更新成功"}

@app.post("/api/config/mysql/test")
def test_mysql_connection(config: MySQLConfigModel):
    success, msg = DBManager.test_connection(config.dict())
    return {"success": success, "message": msg}

@app.get("/api/datasources/mysql")
def list_mysql_datasources():
    return DBManager.get_all_datasources()

@app.post("/api/datasources/mysql")
def create_mysql_datasource(ds: MySQLDatasourceModel):
    conn = get_db()
    cursor = conn.cursor()
    try:
        if ds.is_default:
            cursor.execute("UPDATE mysql_datasources SET is_default = 0")
            
        cursor.execute("""
            INSERT INTO mysql_datasources (name, host, port, user, password, database, charset, is_default, remark)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (ds.name.strip(), ds.host.strip(), ds.port, ds.user.strip(), ds.password, ds.database.strip(), ds.charset or 'utf8mb4', 1 if ds.is_default else 0, ds.remark or ""))
        conn.commit()
        ds_id = cursor.lastrowid
        
        if ds.is_default:
            cursor.execute("UPDATE sys_configs SET value = ? WHERE key = 'mysql_config'", (json.dumps({
                "host": ds.host.strip(), "port": ds.port, "user": ds.user.strip(),
                "password": ds.password, "database": ds.database.strip(), "charset": ds.charset or 'utf8mb4'
            }),))
            conn.commit()
            
        conn.close()
        return {"status": "ok", "id": ds_id, "message": f"成功创建数据源 [{ds.name}]"}
    except Exception as e:
        conn.close()
        raise HTTPException(status_code=400, detail=f"保存数据源失败: {e}")

@app.put("/api/datasources/mysql/{ds_id}")
def update_mysql_datasource(ds_id: int, ds: MySQLDatasourceModel):
    conn = get_db()
    cursor = conn.cursor()
    try:
        if ds.is_default:
            cursor.execute("UPDATE mysql_datasources SET is_default = 0")

        cursor.execute("""
            UPDATE mysql_datasources
            SET name = ?, host = ?, port = ?, user = ?, password = ?, database = ?, charset = ?, is_default = ?, remark = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
        """, (ds.name.strip(), ds.host.strip(), ds.port, ds.user.strip(), ds.password, ds.database.strip(), ds.charset or 'utf8mb4', 1 if ds.is_default else 0, ds.remark or "", ds_id))
        conn.commit()

        if ds.is_default:
            cursor.execute("UPDATE sys_configs SET value = ? WHERE key = 'mysql_config'", (json.dumps({
                "host": ds.host.strip(), "port": ds.port, "user": ds.user.strip(),
                "password": ds.password, "database": ds.database.strip(), "charset": ds.charset or 'utf8mb4'
            }),))
            conn.commit()

        conn.close()
        return {"status": "ok", "message": f"成功更新数据源 [{ds.name}]"}
    except Exception as e:
        conn.close()
        raise HTTPException(status_code=400, detail=f"更新数据源失败: {e}")

@app.delete("/api/datasources/mysql/{ds_id}")
def delete_mysql_datasource(ds_id: int):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT COUNT(*) FROM mysql_datasources")
    count = cursor.fetchone()[0]
    if count <= 1:
        conn.close()
        raise HTTPException(status_code=400, detail="至少需要保留一个 MySQL 数据源，不可全部删除")

    cursor.execute("SELECT * FROM mysql_datasources WHERE id = ?", (ds_id,))
    target = cursor.fetchone()
    if not target:
        conn.close()
        raise HTTPException(status_code=404, detail="指定数据源不存在")

    # 检查是否有场景正在使用此数据源
    cursor.execute("SELECT COUNT(*) FROM scenarios WHERE datasource_id = ?", (ds_id,))
    used_count = cursor.fetchone()[0]
    if used_count > 0:
        conn.close()
        raise HTTPException(status_code=400, detail=f"该数据源当前正被 {used_count} 个监控场景使用，请先将对应场景切换到其他数据源后再删除")

    cursor.execute("DELETE FROM mysql_datasources WHERE id = ?", (ds_id,))
    
    # 如果删除的是默认数据源，自动将第一个剩余数据源设为默认
    if target["is_default"]:
        cursor.execute("SELECT id, host, port, user, password, database, charset FROM mysql_datasources ORDER BY id ASC LIMIT 1")
        new_def = cursor.fetchone()
        if new_def:
            cursor.execute("UPDATE mysql_datasources SET is_default = 1 WHERE id = ?", (new_def["id"],))
            cursor.execute("UPDATE sys_configs SET value = ? WHERE key = 'mysql_config'", (json.dumps({
                "host": new_def["host"], "port": new_def["port"], "user": new_def["user"],
                "password": new_def["password"], "database": new_def["database"], "charset": new_def["charset"]
            }),))
            
    conn.commit()
    conn.close()
    return {"status": "ok", "message": "成功删除数据源"}

@app.post("/api/datasources/mysql/{ds_id}/set-default")
def set_default_mysql_datasource(ds_id: int):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM mysql_datasources WHERE id = ?", (ds_id,))
    target = cursor.fetchone()
    if not target:
        conn.close()
        raise HTTPException(status_code=404, detail="指定数据源不存在")

    cursor.execute("UPDATE mysql_datasources SET is_default = 0")
    cursor.execute("UPDATE mysql_datasources SET is_default = 1 WHERE id = ?", (ds_id,))
    cursor.execute("UPDATE sys_configs SET value = ? WHERE key = 'mysql_config'", (json.dumps({
        "host": target["host"], "port": target["port"], "user": target["user"],
        "password": target["password"], "database": target["database"], "charset": target["charset"]
    }),))
    conn.commit()
    conn.close()
    return {"status": "ok", "message": f"已将 [{target['name']}] 设置为默认 MySQL 数据源"}

@app.post("/api/datasources/mysql/test")
def test_datasource_connection(ds: MySQLDatasourceModel):
    success, msg = DBManager.test_connection(ds.dict())
    return {"success": success, "message": msg}

@app.post("/api/datasources/mysql/{ds_id}/test")
def test_datasource_by_id(ds_id: int):
    ds = DBManager.get_datasource_by_id(ds_id)
    if not ds:
        raise HTTPException(status_code=404, detail="指定数据源不存在")
    success, msg = DBManager.test_connection(ds)
    return {"success": success, "message": msg}

@app.get("/api/config/interval")
def get_interval():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT value FROM sys_configs WHERE key = 'interval_seconds'")
    row = cursor.fetchone()
    conn.close()
    return {"interval_seconds": int(row['value']) if row else 60}

@app.post("/api/config/interval")
def update_interval(payload: Dict[str, int]):
    sec = payload.get("interval_seconds", 60)
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("UPDATE sys_configs SET value = ? WHERE key = 'interval_seconds'", (str(sec),))
    conn.commit()
    conn.close()
    return {"status": "ok", "message": "监控轮询间隔已保存"}

@app.get("/api/config/base-url")
def get_base_url():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT value FROM sys_configs WHERE key = 'server_base_url'")
    row = cursor.fetchone()
    conn.close()
    return {"server_base_url": row['value'] if row else "http://127.0.0.1:8000"}

@app.post("/api/config/base-url")
def update_base_url(payload: Dict[str, str]):
    base_url = payload.get("server_base_url", "http://127.0.0.1:8000").rstrip('/')
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("INSERT OR REPLACE INTO sys_configs (key, value) VALUES ('server_base_url', ?)", (base_url,))
    conn.commit()
    conn.close()
    return {"status": "ok", "message": "外网/服务基础访问地址已更新"}

# ----------------- 场景管理 CRUD API -----------------

@app.get("/api/scenarios")
def list_scenarios():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT s.*, ds.name as datasource_name
        FROM scenarios s
        LEFT JOIN mysql_datasources ds ON s.datasource_id = ds.id
        ORDER BY s.id DESC
    """)
    rows = [dict(r) for r in cursor.fetchall()]
    conn.close()
    for r in rows:
        r['actions'] = json.loads(r['actions_json']) if r.get('actions_json') else []
        r['datasource_id'] = r.get('datasource_id') or 0
    return rows

@app.post("/api/scenarios")
def create_scenario(sc: ScenarioModel):
    conn = get_db()
    cursor = conn.cursor()
    try:
        cursor.execute("""
        INSERT INTO scenarios (name, description, sql_text, enabled, send_mode, order_key_field, stock_threshold, target_warehouses, dedup_mode, actions_json, data_source, datasource_id, api_config_json, manual_orders_text, last_incremental_time, cron_expr)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (sc.name, sc.description, sc.sql_text or "", sc.enabled, sc.send_mode, sc.order_key_field, sc.stock_threshold if sc.stock_threshold is not None else 10, sc.target_warehouses or "", sc.dedup_mode or "water_level", json.dumps(sc.actions), sc.data_source or "mysql", sc.datasource_id or 0, sc.api_config_json or "", sc.manual_orders_text or "", sc.last_incremental_time, sc.cron_expr or ""))
        conn.commit()
        sc_id = cursor.lastrowid
        conn.close()
        return {"status": "ok", "id": sc_id, "message": "新建监控场景成功"}
    except Exception as e:
        conn.close()
        raise HTTPException(status_code=400, detail=f"保存失败，场景名称可能重复: {e}")

@app.put("/api/scenarios/{sc_id}")
def update_scenario(sc_id: int, sc: ScenarioModel):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("""
    UPDATE scenarios 
    SET name = ?, description = ?, sql_text = ?, enabled = ?, send_mode = ?, order_key_field = ?, stock_threshold = ?, target_warehouses = ?, dedup_mode = ?, actions_json = ?, data_source = ?, datasource_id = ?, api_config_json = ?, manual_orders_text = ?, last_incremental_time = ?, cron_expr = ?, updated_at = CURRENT_TIMESTAMP
    WHERE id = ?
    """, (sc.name, sc.description, sc.sql_text or "", sc.enabled, sc.send_mode, sc.order_key_field, sc.stock_threshold if sc.stock_threshold is not None else 10, sc.target_warehouses or "", sc.dedup_mode or "water_level", json.dumps(sc.actions), sc.data_source or "mysql", sc.datasource_id or 0, sc.api_config_json or "", sc.manual_orders_text or "", sc.last_incremental_time, sc.cron_expr or "", sc_id))
    conn.commit()
    conn.close()
    return {"status": "ok", "message": "场景更新成功"}

@app.delete("/api/scenarios/{sc_id}")
def delete_scenario(sc_id: int):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM scenarios WHERE id = ?", (sc_id,))
    conn.commit()
    conn.close()
    return {"status": "ok", "message": "场景已成功删除"}

@app.get("/api/scenarios/{sc_id}/export")
def export_scenario_config(sc_id: int):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM scenarios WHERE id = ?", (sc_id,))
    row = cursor.fetchone()
    conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="指定场景不存在")
    
    r = dict(row)
    # 构建结构化的场景导出 JSON 配置包
    export_data = {
        "version": "1.0",
        "type": "scenario_config",
        "exported_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "scenario": {
            "name": r.get("name"),
            "description": r.get("description") or "",
            "sql_text": r.get("sql_text") or "",
            "enabled": r.get("enabled", 1),
            "send_mode": r.get("send_mode") or "batch",
            "order_key_field": r.get("order_key_field") or "订单号",
            "data_source": r.get("data_source") or "mysql",
            "datasource_id": r.get("datasource_id") or 0,
            "cron_expr": r.get("cron_expr") or "",
            "stock_threshold": r.get("stock_threshold") if r.get("stock_threshold") is not None else 10,
            "target_warehouses": r.get("target_warehouses") or "",
            "dedup_mode": r.get("dedup_mode") or "water_level",
            "actions": json.loads(r['actions_json']) if r.get('actions_json') else [],
            "api_config": json.loads(r['api_config_json']) if r.get('api_config_json') else None,
            "manual_orders_text": r.get("manual_orders_text") or ""
        }
    }
    
    filename = f"scenario_config_{r.get('name')}.json"
    encoded_filename = urllib.parse.quote(filename)
    headers = {
        "Content-Disposition": f"attachment; filename*=UTF-8''{encoded_filename}"
    }
    return JSONResponse(content=export_data, headers=headers)


@app.post("/api/scenarios/import")
def import_scenario_config(payload: Dict[str, Any]):
    # 支持直接上传场景对象或配置包包裹格式
    sc_data = payload.get("scenario") if "scenario" in payload else payload
    if not sc_data or not isinstance(sc_data, dict):
        raise HTTPException(status_code=400, detail="导入配置格式非法")
    
    name = sc_data.get("name")
    if not name or not str(name).strip():
        raise HTTPException(status_code=400, detail="场景配置缺失必填字段: name")
    
    name = str(name).strip()
    description = sc_data.get("description", "")
    sql_text = sc_data.get("sql_text", "")
    enabled = 1 if sc_data.get("enabled", 1) else 0
    send_mode = sc_data.get("send_mode", "batch")
    order_key_field = sc_data.get("order_key_field", "订单号")
    data_source = sc_data.get("data_source", "mysql")
    datasource_id = sc_data.get("datasource_id", 0)
    cron_expr = sc_data.get("cron_expr", "")
    stock_threshold = sc_data.get("stock_threshold", 10)
    target_warehouses = sc_data.get("target_warehouses", "")
    dedup_mode = sc_data.get("dedup_mode", "water_level")
    actions = sc_data.get("actions", [])
    api_config = sc_data.get("api_config", None)
    api_config_json = json.dumps(api_config) if api_config else ""
    manual_orders_text = sc_data.get("manual_orders_text", "")
    actions_json = json.dumps(actions)
    
    conn = get_db()
    cursor = conn.cursor()
    
    # 判断同名场景是否存在
    cursor.execute("SELECT id FROM scenarios WHERE name = ?", (name,))
    exist = cursor.fetchone()
    
    if exist:
        sc_id = exist["id"]
        cursor.execute("""
        UPDATE scenarios 
        SET description = ?, sql_text = ?, enabled = ?, send_mode = ?, order_key_field = ?, stock_threshold = ?, target_warehouses = ?, dedup_mode = ?, actions_json = ?, data_source = ?, datasource_id = ?, api_config_json = ?, manual_orders_text = ?, cron_expr = ?, updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
        """, (description, sql_text, enabled, send_mode, order_key_field, stock_threshold, target_warehouses, dedup_mode, actions_json, data_source, datasource_id, api_config_json, manual_orders_text, cron_expr, sc_id))
        msg = f"检测到同名场景 [{name}]，已更新覆盖所有配置！"
    else:
        cursor.execute("""
        INSERT INTO scenarios (name, description, sql_text, enabled, send_mode, order_key_field, stock_threshold, target_warehouses, dedup_mode, actions_json, data_source, datasource_id, api_config_json, manual_orders_text, cron_expr)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (name, description, sql_text, enabled, send_mode, order_key_field, stock_threshold, target_warehouses, dedup_mode, actions_json, data_source, datasource_id, api_config_json, manual_orders_text, cron_expr))
        sc_id = cursor.lastrowid
        msg = f"成功导入新建监控场景 [{name}]！"
        
    conn.commit()
    conn.close()
    return {"status": "ok", "id": sc_id, "message": msg}


@app.post("/api/scenarios/{sc_id}/toggle")
def toggle_scenario(sc_id: int, payload: Dict[str, int]):
    enabled = payload.get("enabled", 1)
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("UPDATE scenarios SET enabled = ? WHERE id = ?", (enabled, sc_id))
    conn.commit()
    conn.close()
    return {"status": "ok", "message": f"场景开关已调整为 {'启用' if enabled else '禁用'}"}

# ----------------- 数据源测试与手动试运行 -----------------

@app.post("/api/scenarios/test-sql")
def test_scenario_sql(payload: TestSQLModel):
    try:
        results = DBManager.fetch_all(payload.sql_text, datasource_id=payload.datasource_id)
        return {
            "success": True,
            "total": len(results),
            "rows": results,
            "columns": list(results[0].keys()) if results else []
        }
    except Exception as e:
        return {"success": False, "message": f"SQL 执行异常: {str(e)}"}

@app.post("/api/scenarios/test-api")
def test_scenario_api(payload: TestAPIModel):
    import requests
    import datetime
    from mabang_auth import fetch_mabang_api, fetch_mabang_api_paginated
    from time_utils import replace_time_placeholders
    try:
        method = (payload.method or "GET").upper()
        url = payload.url.strip()
        auth_type = (payload.auth_type or "none").lower()
        incremental_fmt = payload.incremental_fmt or "datetime"

        now_dt = datetime.datetime.now()
        
        # 优先从在线测试请求参数中读取指定的 last_incremental_time
        user_last_time = (payload.last_incremental_time or "").strip()
        if user_last_time:
            formatted_last_time = user_last_time
        else:
            # 未指定时，默认使用 7 天前的系统时间作为测试起始点（防止触发马帮跨度限制）
            formatted_last_time = (now_dt - datetime.timedelta(days=6)).strftime("%Y-%m-%d 00:00:00")

        url = replace_time_placeholders(url, now_dt=now_dt, last_time_str=formatted_last_time, incremental_fmt=incremental_fmt)
        body_text = replace_time_placeholders(payload.body or "", now_dt=now_dt, last_time_str=formatted_last_time, incremental_fmt=incremental_fmt)
        headers_text = replace_time_placeholders(payload.headers or "", now_dt=now_dt, last_time_str=formatted_last_time, incremental_fmt=incremental_fmt)

        if auth_type == "mabang":
            if not payload.appkey or not payload.secret or not payload.api_name:
                return {"success": False, "message": "马帮鉴权必须提供 appkey, secret 和 api_name"}
            
            headers_dict = {}
            if headers_text and headers_text.strip():
                try:
                    headers_dict = json.loads(headers_text.strip())
                except Exception:
                    for line in headers_text.strip().splitlines():
                        if ":" in line:
                            k, v = line.split(":", 1)
                            headers_dict[k.strip()] = v.strip()

            success, res_json, msg, all_rows = fetch_mabang_api_paginated(
                url=url or "https://gwapi.mabangerp.com/api/v2",
                appkey=payload.appkey,
                secret=payload.secret,
                api_name=payload.api_name,
                version=payload.version or "1",
                data=body_text,
                method=method,
                headers=headers_dict,
                page_size=payload.page_size,
                max_pages=payload.max_pages,
                data_path=payload.data_path or ""
            )
            if not success:
                return {"success": False, "message": msg, "data": res_json}
            rows = all_rows
        else:
            if not url:
                return {"success": False, "message": "请求 URL 不能为空"}
                
            headers = {}
            if headers_text and headers_text.strip():
                try:
                    headers = json.loads(headers_text.strip())
                except Exception:
                    for line in headers_text.strip().splitlines():
                        if ":" in line:
                            k, v = line.split(":", 1)
                            headers[k.strip()] = v.strip()
                            
            body_data = None
            json_data = None
            if body_text and body_text.strip():
                try:
                    json_data = json.loads(body_text.strip())
                except Exception:
                    body_data = body_text.strip()
                    
            resp = requests.request(method, url, headers=headers, data=body_data, json=json_data, timeout=30)
            res_json = resp.json()
        
            # 数据路径提取
            rows = res_json
            if payload.data_path and payload.data_path.strip():
                for p in payload.data_path.strip().split("."):
                    if isinstance(rows, dict) and p in rows:
                        rows = rows[p]
                    elif isinstance(rows, list) and p.isdigit():
                        idx = int(p)
                        if 0 <= idx < len(rows):
                            rows = rows[idx]
            elif isinstance(res_json, dict) and "data" in res_json and isinstance(res_json["data"], dict) and "data" in res_json["data"]:
                # 兼容马帮等接口自动下钻到 data.data (如 data.data 是列表或字典)
                rows = res_json["data"]["data"]
                        
        if isinstance(rows, dict):
            rows = [rows]
        elif not isinstance(rows, list):
            rows = [{"val": str(rows)}]
            
        def flatten_dict(d, parent_key='', sep='.'):
            items = []
            if isinstance(d, dict):
                for k, v in d.items():
                    new_key = f"{parent_key}{sep}{k}" if parent_key else str(k)
                    if isinstance(v, dict):
                        items.extend(flatten_dict(v, new_key, sep=sep).items())
                    elif isinstance(v, list):
                        if not v:
                            items.append((new_key, ""))
                        elif all(not isinstance(x, (dict, list)) for x in v):
                            items.append((new_key, ",".join(str(x) for x in v)))
                        else:
                            items.append((new_key, json.dumps(v, ensure_ascii=False)))
                    else:
                        items.append((new_key, v))
            else:
                items.append((parent_key or "val", d))
            return dict(items)

        flat_rows = []
        all_cols_set = {}
        for r in rows:
            if isinstance(r, dict):
                fr = flatten_dict(r)
                flat_rows.append(fr)
                for k in fr.keys():
                    all_cols_set[k] = True
            else:
                fr = {"val": str(r)}
                flat_rows.append(fr)
                all_cols_set["val"] = True

        columns = list(all_cols_set.keys())
        return {
            "success": True,
            "total": len(flat_rows),
            "rows": flat_rows,
            "columns": columns
        }
    except Exception as e:
        return {"success": False, "message": f"API 请求失败: {str(e)}"}

@app.post("/api/scenarios/test-manual")
def test_scenario_manual(payload: TestManualModel):
    import re
    raw = payload.text or ""
    lines = [item.strip() for item in re.split(r'[\r\n,]+', raw) if item.strip()]
    rows = [{"订单号": item} for item in lines]
    return {
        "success": True,
        "total": len(rows),
        "rows": rows,
        "columns": ["订单号"]
    }

@app.post("/api/scenarios/{sc_id}/run")
def run_single_scenario(sc_id: int):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM scenarios WHERE id = ?", (sc_id,))
    sc = cursor.fetchone()
    conn.close()
    if not sc:
        raise HTTPException(status_code=404, detail="目标场景不存在")
    
    sc_dict = dict(sc)
    res = engine.run_scenario(sc_dict)
    # 手动触发时更新上次运行时间，避免影响下一次 Cron 计算
    engine.scenario_last_run[sc_dict.get("id")] = time.time()
    return res

@app.post("/api/scenarios/run-all")
def run_all_scenarios():
    res = engine.run_all_enabled()
    return {"status": "ok", "details": res}

# ----------------- 触发日志与防重记录查看 -----------------

@app.get("/api/logs")
def get_execution_logs(scenario_name: str = "", status: str = "", order_key: str = "", limit: int = 200):
    conn = get_db()
    cursor = conn.cursor()
    query = "SELECT * FROM execution_logs WHERE 1=1"
    params = []

    if scenario_name:
        query += " AND scenario_name = ?"
        params.append(scenario_name)
    if status:
        query += " AND status = ?"
        params.append(status)
    if order_key:
        query += " AND order_key LIKE ?"
        params.append(f"%{order_key}%")

    query += " ORDER BY id DESC LIMIT ?"
    params.append(limit)

    cursor.execute(query, tuple(params))
    rows = [dict(r) for r in cursor.fetchall()]
    conn.close()
    return rows

@app.get("/api/dedup/records")
def get_dedup_records():
    from action_handler import ActionHandler
    engine.dedup_manager._load()
    records = dict(engine.dedup_manager.processed_records)
    items = []

    # 预先查询全量店铺映射，提高性能
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT shop_name, user_name FROM shop_user_mappings")
    shop_map = {row["shop_name"]: row["user_name"] for row in cursor.fetchall()}
    conn.close()

    for r, info in records.items():
        if ":" in r:
            parts = r.split(":", 1)
            s_name, o_key = parts[0], parts[1]
        else:
            s_name, o_key = "未知场景", r

        shop_name = info.get("shop_name", "") if isinstance(info, dict) else ""
        user_name = info.get("user_name", "") if isinstance(info, dict) else ""

        # 如果防重记录中尚未关联责任人，尝试根据店铺名称自动匹配
        if shop_name and not user_name:
            user_name = shop_map.get(shop_name, "未绑定")
        elif not shop_name:
            shop_name = "-"
            user_name = "-"

        created_at = info.get("created_at", "") if isinstance(info, dict) else ""
        record_time = ""
        if isinstance(info, dict):
            record_time = info.get("record_time", "")
            if not record_time and info.get("timestamp"):
                try:
                    record_time = datetime.datetime.fromtimestamp(info["timestamp"]).strftime("%Y-%m-%d %H:%M:%S")
                except Exception:
                    record_time = ""

        items.append({
            "scenario_name": s_name, 
            "order_key": o_key, 
            "shop_name": shop_name,
            "user_name": user_name,
            "created_at": created_at,
            "record_time": record_time or "-",
            "raw": r
        })
    return {"total": len(items), "items": items}

@app.get("/api/dedup/export")
def export_dedup_records(scenario_name: str = None, search_key: str = None):
    from excel_exporter import ExcelExporter
    engine.dedup_manager._load()
    records = dict(engine.dedup_manager.processed_records)

    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT shop_name, user_name FROM shop_user_mappings")
    shop_map = {row["shop_name"]: row["user_name"] for row in cursor.fetchall()}
    conn.close()

    rows = []
    for r, info in records.items():
        if ":" in r:
            parts = r.split(":", 1)
            s_name, o_key = parts[0], parts[1]
        else:
            s_name, o_key = "未知场景", r

        shop_name = info.get("shop_name", "") if isinstance(info, dict) else ""
        user_name = info.get("user_name", "") if isinstance(info, dict) else ""
        if shop_name and not user_name:
            user_name = shop_map.get(shop_name, "未绑定")

        created_at = info.get("created_at", "") if isinstance(info, dict) else ""
        record_time = ""
        if isinstance(info, dict):
            record_time = info.get("record_time", "")
            if not record_time and info.get("timestamp"):
                try:
                    record_time = datetime.datetime.fromtimestamp(info["timestamp"]).strftime("%Y-%m-%d %H:%M:%S")
                except Exception:
                    record_time = ""

        # 筛选逻辑
        if scenario_name and s_name != scenario_name:
            continue
        if search_key:
            tokens = [t.strip().lower() for t in re.split(r'[\n,\s;，；]+', search_key) if t.strip()]
            if tokens:
                o_lower = o_key.lower()
                s_lower = shop_name.lower()
                u_lower = user_name.lower()
                matched = any(t in o_lower or t in s_lower or t in u_lower for t in tokens)
                if not matched:
                    continue

        rows.append({
            "场景名称": s_name, 
            "订单标识(单号)": o_key,
            "店铺名称": shop_name or "-",
            "责任人": user_name or "-",
            "订单创建时间": created_at or "-",
            "写入防重时间": record_time or "-"
        })

    if not rows:
        raise HTTPException(status_code=400, detail="暂无符合条件的防重记录可导出")

    target_name = scenario_name if scenario_name else "全部场景"
    file_path, rel_url = ExcelExporter.generate_excel(f"防重订单记录_{target_name}", rows)
    if not rel_url:
        raise HTTPException(status_code=500, detail="生成 Excel 文件失败")

    return {"status": "ok", "download_url": rel_url, "total": len(rows)}

@app.post("/api/dedup/add-item")
def add_dedup_item(payload: Dict[str, Any]):
    scenario_name = str(payload.get("scenario_name", "")).strip()
    order_key_raw = payload.get("order_key") or payload.get("order_keys")
    if not scenario_name or not order_key_raw:
        raise HTTPException(status_code=400, detail="缺失 scenario_name 或 order_key 参数")
    
    # 支持单号数组或使用换行、逗号、分号分隔的批量单号字符串
    if isinstance(order_key_raw, list):
        raw_keys = [str(k).strip() for k in order_key_raw if str(k).strip()]
    else:
        # 正则或拆分换行、逗号、分号、空格
        import re
        raw_keys = [k.strip() for k in re.split(r'[\r\n,;\s]+', str(order_key_raw)) if k.strip()]
    
    if not raw_keys:
        raise HTTPException(status_code=400, detail="未提取到有效的订单单号")

    added_count = 0
    for key in raw_keys:
        engine.dedup_manager.mark_processed(scenario_name, key)
        added_count += 1

    return {"status": "ok", "message": f"成功为场景 [{scenario_name}] 批量添加 {added_count} 条防重记录", "count": added_count}

@app.post("/api/dedup/batch-remove")
def batch_remove_dedup_items(payload: Dict[str, Any]):
    items = payload.get("items", [])
    if not items or not isinstance(items, list):
        raise HTTPException(status_code=400, detail="缺失有效的 items 列表")
    
    deleted_count = 0
    for item in items:
        if isinstance(item, dict):
            s_name = str(item.get("scenario_name", "")).strip()
            o_key = str(item.get("order_key", "")).strip()
            if s_name and o_key:
                if engine.dedup_manager.remove_record(s_name, o_key):
                    deleted_count += 1
    return {"status": "ok", "message": f"成功批量删除 {deleted_count} 条防重记录", "count": deleted_count}

@app.post("/api/dedup/remove-item")
def remove_dedup_item(payload: Dict[str, str]):
    scenario_name = payload.get("scenario_name", "").strip()
    order_key = payload.get("order_key", "").strip()
    if not scenario_name or not order_key:
        raise HTTPException(status_code=400, detail="缺失 scenario_name 或 order_key 参数")
    
    success = engine.dedup_manager.remove_record(scenario_name, order_key)
    if success:
        return {"status": "ok", "message": f"成功删除防重记录: [{scenario_name}] - {order_key}"}
    else:
        return {"status": "error", "message": "目标防重记录不存在或已被删除"}

@app.post("/api/dedup/archive-clean")
def archive_and_clean_dedup(payload: Dict[str, Any]):
    """
    归档并清理指定天数以上的历史防重记录
    """
    days = int(payload.get("days", 60))
    scenario_name = str(payload.get("scenario_name", "")).strip()
    if days < 1:
        raise HTTPException(status_code=400, detail="清理天数必须大于等于 1 天")

    res = engine.dedup_manager.archive_and_clean_older_than(days=days, scenario_name=scenario_name)
    return {
        "status": "ok",
        "message": f"成功归档并清理 {res['archived_count']} 条防重记录（超过 {days} 天，已归档至历史库）",
        "data": res
    }

@app.get("/api/dedup/archived/records")
def get_archived_dedup_records(scenario_name: str = "", search_key: str = "", page: int = 1, page_size: int = 50):
    """
    分页查询已归档的历史防重记录
    """
    conn = get_db()
    cursor = conn.cursor()

    where_clauses = ["1=1"]
    params = []

    if scenario_name:
        where_clauses.append("scenario_name = ?")
        params.append(scenario_name)

    if search_key:
        import re
        tokens = [t.strip() for t in re.split(r'[\n,\s;，；]+', search_key) if t.strip()]
        if tokens:
            sub_clauses = []
            for t in tokens:
                sub_clauses.append("(order_key LIKE ? OR shop_name LIKE ? OR user_name LIKE ?)")
                term = f"%{t}%"
                params.extend([term, term, term])
            where_clauses.append("(" + " OR ".join(sub_clauses) + ")")

    where_sql = " AND ".join(where_clauses)

    # 查总数
    cursor.execute(f"SELECT COUNT(*) FROM archived_dedup_records WHERE {where_sql}", tuple(params))
    total = cursor.fetchone()[0]

    # 分页查数据
    limit = max(1, page_size)
    offset = (max(1, page) - 1) * limit
    cursor.execute(
        f"SELECT * FROM archived_dedup_records WHERE {where_sql} ORDER BY id DESC LIMIT ? OFFSET ?",
        tuple(params + [limit, offset])
    )
    rows = [dict(r) for r in cursor.fetchall()]
    conn.close()

    return {
        "total": total,
        "page": page,
        "page_size": limit,
        "items": rows
    }

@app.get("/api/dedup/archived/export")
def export_archived_dedup_records(scenario_name: str = "", search_key: str = ""):
    from excel_exporter import ExcelExporter
    conn = get_db()
    cursor = conn.cursor()

    where_clauses = ["1=1"]
    params = []

    if scenario_name:
        where_clauses.append("scenario_name = ?")
        params.append(scenario_name)

    if search_key:
        import re
        tokens = [t.strip() for t in re.split(r'[\n,\s;，；]+', search_key) if t.strip()]
        if tokens:
            sub_clauses = []
            for t in tokens:
                sub_clauses.append("(order_key LIKE ? OR shop_name LIKE ? OR user_name LIKE ?)")
                term = f"%{t}%"
                params.extend([term, term, term])
            where_clauses.append("(" + " OR ".join(sub_clauses) + ")")

    where_sql = " AND ".join(where_clauses)
    cursor.execute(f"SELECT * FROM archived_dedup_records WHERE {where_sql} ORDER BY id DESC LIMIT 20000", tuple(params))
    rows_data = [dict(r) for r in cursor.fetchall()]
    conn.close()

    if not rows_data:
        raise HTTPException(status_code=400, detail="暂无符合条件的历史归档记录可导出")

    export_rows = []
    for r in rows_data:
        export_rows.append({
            "场景名称": r.get("scenario_name", "-"),
            "订单标识(单号)": r.get("order_key", "-"),
            "店铺名称": r.get("shop_name", "-"),
            "责任人": r.get("user_name", "-"),
            "订单创建时间": r.get("order_created_at", "-"),
            "写入防重时间": r.get("record_time", "-"),
            "归档时间": r.get("archived_at", "-")
        })

    target_name = scenario_name if scenario_name else "全部场景"
    file_path, rel_url = ExcelExporter.generate_excel(f"历史归档防重记录_{target_name}", export_rows)
    if not rel_url:
        raise HTTPException(status_code=500, detail="生成 Excel 文件失败")

    return {"status": "ok", "download_url": rel_url, "total": len(export_rows)}

# ----------------- 水位追踪表状态查询与管理 API -----------------

@app.get("/api/stock-water-level/states")
def get_stock_water_level_states(scenario_name: str = None, search_key: str = None, is_alerted: Optional[int] = None):
    conn = get_db()
    cursor = conn.cursor()
    query = "SELECT * FROM stock_water_level_state WHERE 1=1"
    params = []
    
    if scenario_name:
        query += " AND scenario_name = ?"
        params.append(scenario_name)
    if is_alerted is not None:
        query += " AND is_alerted = ?"
        params.append(is_alerted)
    if search_key:
        query += " AND (stock_key LIKE ? OR stock_sku LIKE ? OR warehouse_id LIKE ? OR warehouse_name LIKE ?)"
        term = f"%{search_key.strip()}%"
        params.extend([term, term, term, term])
        
    query += " ORDER BY updated_at DESC LIMIT 500"
    cursor.execute(query, tuple(params))
    rows = [dict(r) for r in cursor.fetchall()]
    conn.close()
    return {"total": len(rows), "items": rows}

@app.post("/api/stock-water-level/reset")
def reset_stock_water_level_state(payload: Dict[str, Any]):
    scenario_name = payload.get("scenario_name", "").strip()
    stock_key = payload.get("stock_key", "").strip()
    conn = get_db()
    cursor = conn.cursor()
    if scenario_name and stock_key:
        cursor.execute("UPDATE stock_water_level_state SET is_alerted = 0, updated_at = CURRENT_TIMESTAMP WHERE scenario_name = ? AND stock_key = ?", (scenario_name, stock_key))
    elif scenario_name:
        cursor.execute("UPDATE stock_water_level_state SET is_alerted = 0, updated_at = CURRENT_TIMESTAMP WHERE scenario_name = ?", (scenario_name,))
    conn.commit()
    conn.close()
    return {"status": "ok", "message": "解锁复位成功"}

@app.post("/api/stock-water-level/upsert")
def upsert_stock_water_level_state(payload: Dict[str, Any]):
    scenario_name = payload.get("scenario_name", "").strip()
    stock_sku = payload.get("stock_sku", "").strip()
    warehouse_id = payload.get("warehouse_id", "").strip()
    warehouse_name = payload.get("warehouse_name", "").strip()
    stock_key = payload.get("stock_key", "").strip()
    last_stock = int(payload.get("last_stock", 0))
    is_alerted = int(payload.get("is_alerted", 1))
    mute_alert = int(payload.get("mute_alert", 0))

    if not scenario_name or not stock_sku:
        raise HTTPException(status_code=400, detail="场景名称与 SKU 不能为空")

    if not stock_key:
        stock_key = f"{warehouse_id}-{stock_sku}" if warehouse_id else stock_sku

    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("""
    INSERT INTO stock_water_level_state (scenario_name, stock_key, warehouse_id, warehouse_name, stock_sku, is_alerted, last_stock, mute_alert, updated_at)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
    ON CONFLICT(scenario_name, stock_key) DO UPDATE SET
        warehouse_id = excluded.warehouse_id,
        warehouse_name = excluded.warehouse_name,
        stock_sku = excluded.stock_sku,
        is_alerted = excluded.is_alerted,
        last_stock = excluded.last_stock,
        mute_alert = excluded.mute_alert,
        updated_at = CURRENT_TIMESTAMP
    """, (scenario_name, stock_key, warehouse_id, warehouse_name, stock_sku, is_alerted, last_stock, mute_alert))
    conn.commit()
    conn.close()
    return {"status": "ok", "message": f"成功保存水位追踪记录 [{stock_key}]"}

@app.post("/api/stock-water-level/toggle-mute")
def toggle_mute_stock_water_level_state(payload: Dict[str, Any]):
    item_id = payload.get("id")
    mute_alert = int(payload.get("mute_alert", 0))
    scenario_name = payload.get("scenario_name", "").strip()
    stock_key = payload.get("stock_key", "").strip()

    conn = get_db()
    cursor = conn.cursor()
    if item_id:
        cursor.execute("UPDATE stock_water_level_state SET mute_alert = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (mute_alert, item_id))
    elif scenario_name and stock_key:
        cursor.execute("UPDATE stock_water_level_state SET mute_alert = ?, updated_at = CURRENT_TIMESTAMP WHERE scenario_name = ? AND stock_key = ?", (mute_alert, scenario_name, stock_key))
    else:
        conn.close()
        raise HTTPException(status_code=400, detail="缺失目标记录标识")

    conn.commit()
    conn.close()
    state_str = "已开启屏蔽提醒" if mute_alert == 1 else "已取消屏蔽 (正常提醒)"
    return {"status": "ok", "message": state_str}

@app.post("/api/stock-water-level/delete")
def delete_stock_water_level_state(payload: Dict[str, Any]):
    item_id = payload.get("id")
    scenario_name = payload.get("scenario_name", "").strip()
    stock_key = payload.get("stock_key", "").strip()

    conn = get_db()
    cursor = conn.cursor()
    if item_id:
        cursor.execute("DELETE FROM stock_water_level_state WHERE id = ?", (item_id,))
    elif scenario_name and stock_key:
        cursor.execute("DELETE FROM stock_water_level_state WHERE scenario_name = ? AND stock_key = ?", (scenario_name, stock_key))
    else:
        conn.close()
        raise HTTPException(status_code=400, detail="缺失有效删除主键")

    conn.commit()
    conn.close()
    return {"status": "ok", "message": "已成功删除该水位记录"}

@app.post("/api/stock-water-level/batch-delete")
def batch_delete_stock_water_level_state(payload: Dict[str, Any]):
    ids = payload.get("ids", [])
    keys = payload.get("keys", [])  # 支持按 [{"scenario_name": "...", "stock_key": "..."}, ...] 格式进行删除
    
    conn = get_db()
    cursor = conn.cursor()
    count = 0

    if ids and isinstance(ids, list):
        placeholders = ",".join(["?"] * len(ids))
        cursor.execute(f"DELETE FROM stock_water_level_state WHERE id IN ({placeholders})", tuple(ids))
        count = cursor.rowcount
    elif keys and isinstance(keys, list):
        for k in keys:
            if isinstance(k, dict):
                s_name = k.get("scenario_name")
                s_key = k.get("stock_key")
                if s_name and s_key:
                    cursor.execute("DELETE FROM stock_water_level_state WHERE scenario_name = ? AND stock_key = ?", (s_name, s_key))
                    count += cursor.rowcount
    else:
        conn.close()
        raise HTTPException(status_code=400, detail="缺失有效 ids 或 keys 参数")

    conn.commit()
    conn.close()
    return {"status": "ok", "message": f"已成功批量删除 {count} 条水位记录"}


# ---------------- 物理仓与逻辑仓映射管理 API ----------------

@app.get("/api/physical-warehouses/list")
def get_physical_warehouse_mappings(scenario_name: str = "", keyword: str = "", status: Optional[int] = None):
    conn = get_db()
    cursor = conn.cursor()
    
    sql = "SELECT id, physical_name, logical_warehouses, scenario_name, remark, status, updated_at FROM physical_warehouse_mappings WHERE 1=1"
    params = []

    if scenario_name:
        sql += " AND (scenario_name = '' OR scenario_name = ?)"
        params.append(scenario_name)

    if status is not None:
        sql += " AND status = ?"
        params.append(status)

    if keyword:
        sql += " AND (physical_name LIKE ? OR logical_warehouses LIKE ? OR remark LIKE ?)"
        kw = f"%{keyword}%"
        params.extend([kw, kw, kw])

    sql += " ORDER BY id DESC"
    cursor.execute(sql, params)
    rows = cursor.fetchall()
    conn.close()

    res = []
    for r in rows:
        r_status = r["status"] if ("status" in r.keys() and r["status"] is not None) else 1
        res.append({
            "id": r["id"],
            "physical_name": r["physical_name"],
            "logical_warehouses": r["logical_warehouses"],
            "scenario_name": r["scenario_name"],
            "remark": r["remark"],
            "status": r_status,
            "updated_at": r["updated_at"]
        })
    return {"status": "ok", "data": res}


@app.post("/api/physical-warehouses/upsert")
def upsert_physical_warehouse_mapping(payload: Dict[str, Any]):
    mapping_id = payload.get("id")
    physical_name = payload.get("physical_name", "").strip()
    logical_warehouses = payload.get("logical_warehouses", "").strip()
    scenario_name = payload.get("scenario_name", "").strip()
    remark = payload.get("remark", "").strip()
    status = 1 if payload.get("status") is None else int(payload.get("status"))

    if not physical_name or not logical_warehouses:
        raise HTTPException(status_code=400, detail="物理仓名称与关联逻辑仓列表不能为空")

    conn = get_db()
    cursor = conn.cursor()

    if mapping_id:
        cursor.execute("""
        UPDATE physical_warehouse_mappings
        SET physical_name = ?, logical_warehouses = ?, scenario_name = ?, remark = ?, status = ?, updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
        """, (physical_name, logical_warehouses, scenario_name, remark, status, mapping_id))
    else:
        cursor.execute("""
        INSERT INTO physical_warehouse_mappings (physical_name, logical_warehouses, scenario_name, remark, status, updated_at)
        VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
        """, (physical_name, logical_warehouses, scenario_name, remark, status))

    conn.commit()
    conn.close()
    return {"status": "ok", "message": f"成功保存物理仓映射 [{physical_name}]"}


@app.post("/api/physical-warehouses/toggle-status")
def toggle_physical_warehouse_status(payload: Dict[str, Any]):
    mapping_id = payload.get("id")
    status = payload.get("status")

    if not mapping_id or status is None:
        raise HTTPException(status_code=400, detail="缺失 ID 或 status 参数")

    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("UPDATE physical_warehouse_mappings SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (int(status), mapping_id))
    conn.commit()
    conn.close()
    status_str = "已启用" if int(status) == 1 else "已禁用"
    return {"status": "ok", "message": f"物理仓映射规则 [{status_str}]"}


@app.post("/api/physical-warehouses/delete")
def delete_physical_warehouse_mapping(payload: Dict[str, Any]):
    mapping_id = payload.get("id")
    if not mapping_id:
        raise HTTPException(status_code=400, detail="缺失 ID 参数")

    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM physical_warehouse_mappings WHERE id = ?", (mapping_id,))
    conn.commit()
    conn.close()
    return {"status": "ok", "message": "已成功删除物理仓映射记录"}


@app.post("/api/physical-warehouses/batch-delete")
def batch_delete_physical_warehouse_mappings(payload: Dict[str, Any]):
    ids = payload.get("ids", [])
    if not ids or not isinstance(ids, list):
        raise HTTPException(status_code=400, detail="缺失有效 ids 参数")

    conn = get_db()
    cursor = conn.cursor()
    placeholders = ",".join(["?"] * len(ids))
    cursor.execute(f"DELETE FROM physical_warehouse_mappings WHERE id IN ({placeholders})", ids)
    conn.commit()
    conn.close()
    return {"status": "ok", "message": f"成功批量删除 {len(ids)} 条物理仓映射记录"}

@app.post("/api/dedup/remove-scenario")
def remove_dedup_scenario(payload: Dict[str, str]):
    scenario_name = payload.get("scenario_name", "").strip()
    if not scenario_name:
        raise HTTPException(status_code=400, detail="缺失 scenario_name 参数")
    
    count = engine.dedup_manager.remove_scenario_records(scenario_name)
    return {"status": "ok", "message": f"成功清空场景 [{scenario_name}] 下的 {count} 条防重记录"}

@app.post("/api/dedup/clear")
def clear_dedup_records():
    engine.dedup_manager.clear_all()
    return {"status": "ok", "message": "防重纪录库已清空"}

# 静态 UI 文件挂载
app.mount("/static", StaticFiles(directory="static"), name="static")

@app.get("/")
def read_root():
    return FileResponse("static/index.html")

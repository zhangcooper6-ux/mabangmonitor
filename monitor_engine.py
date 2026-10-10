import time
import json
import logging
from typing import Dict, Any, List

from db_manager import DBManager
from dedup import DedupManager
from action_handler import ActionHandler
from app_db import get_db
from mabang_auth import fetch_mabang_api, fetch_mabang_api_paginated

logger = logging.getLogger("OrderMonitor.Engine")

class OrderMonitorEngine:
    def __init__(self):
        self.dedup_manager = DedupManager("processed_orders.json")
        self.scenario_last_run = {}  # 记录场景上次触发的时间戳

    def run_scenario(self, scenario: Dict[str, Any]) -> Dict[str, Any]:
        name = scenario.get("name")
        enabled = scenario.get("enabled", 1)
        if not enabled:
            logger.info(f"场景 [{name}] 未启用，跳过执行。")
            return {"scenario": name, "total": 0, "processed": 0, "status": "SKIPPED"}

        data_source = scenario.get("data_source", "mysql").lower()
        rows = []
        
        logger.info(f"开始扫描场景: [{name}] (数据源: {data_source})")
        try:
            if data_source == "api":
                import requests
                import datetime
                from mabang_auth import fetch_mabang_api
                api_cfg_raw = scenario.get("api_config_json") or "{}"
                api_cfg = json.loads(api_cfg_raw) if isinstance(api_cfg_raw, str) else api_cfg_raw
                url = api_cfg.get("url", "").strip()
                method = (api_cfg.get("method") or "GET").upper()
                headers_raw = api_cfg.get("headers", "")
                body_raw = api_cfg.get("body", "")
                data_path = api_cfg.get("data_path", "").strip()
                auth_type = (api_cfg.get("auth_type") or "none").lower()
                incremental_field = api_cfg.get("incremental_field", "").strip()
                incremental_fmt = api_cfg.get("incremental_fmt", "datetime").strip()

                # 读取历史增量最后更新时间 (默认 1970-01-01 00:00:00)
                last_inc_time_str = scenario.get("last_incremental_time") or "1970-01-01 00:00:00"
                formatted_last_time = last_inc_time_str
                if incremental_fmt == "timestamp_sec":
                    try:
                        dt = datetime.datetime.strptime(last_inc_time_str, "%Y-%m-%d %H:%M:%S")
                        formatted_last_time = str(int(dt.timestamp()))
                    except Exception:
                        formatted_last_time = "0"
                elif incremental_fmt == "timestamp_ms":
                    try:
                        dt = datetime.datetime.strptime(last_inc_time_str, "%Y-%m-%d %H:%M:%S")
                        formatted_last_time = str(int(dt.timestamp() * 1000))
                    except Exception:
                        formatted_last_time = "0"
                elif incremental_fmt == "iso":
                    try:
                        dt = datetime.datetime.strptime(last_inc_time_str, "%Y-%m-%d %H:%M:%S")
                        formatted_last_time = dt.strftime("%Y-%m-%dT%H:%M:%SZ")
                    except Exception:
                        formatted_last_time = "1970-01-01T00:00:00Z"

                # 格式化 {NOW} 占位符 (按设定的 incremental_fmt 转换为当前时间)
                now_dt = datetime.datetime.now()
                from time_utils import replace_time_placeholders

                # 变量占位符替换 (使用 time_utils 通用替换逻辑，支持固定及动态 PAST_ 占位符)
                url = replace_time_placeholders(url, now_dt=now_dt, last_time_str=formatted_last_time, incremental_fmt=incremental_fmt)
                if body_raw and isinstance(body_raw, str):
                    body_raw = replace_time_placeholders(body_raw, now_dt=now_dt, last_time_str=formatted_last_time, incremental_fmt=incremental_fmt)

                headers = {}
                if headers_raw:
                    headers_processed = replace_time_placeholders(headers_raw, now_dt=now_dt, last_time_str=formatted_last_time, incremental_fmt=incremental_fmt)
                    try:
                        headers = json.loads(headers_processed)
                    except Exception:
                        for line in headers_processed.splitlines():
                            if ":" in line:
                                k, v = line.split(":", 1)
                                headers[k.strip()] = v.strip()

                if auth_type == "mabang":
                    appkey = api_cfg.get("appkey", "").strip()
                    secret = api_cfg.get("secret", "").strip()
                    api_name = api_cfg.get("api_name", "").strip()
                    version = api_cfg.get("version", "1").strip()
                    page_size = api_cfg.get("page_size")
                    max_pages = api_cfg.get("max_pages", 1)
                    
                    if not appkey or not secret or not api_name:
                        raise Exception("马帮 OpenAPI 数据源未配置 appkey, secret 或 api_name")
                    
                    success, res_json, msg, all_rows = fetch_mabang_api_paginated(
                        url=url or "https://gwapi.mabangerp.com/api/v2",
                        appkey=appkey,
                        secret=secret,
                        api_name=api_name,
                        version=version or "1",
                        data=body_raw,
                        method=method,
                        headers=headers,
                        page_size=page_size,
                        max_pages=max_pages,
                        data_path=data_path
                    )
                    if not success:
                        raise Exception(f"马帮 API 数据源拉取失败: {msg}")
                    extracted = all_rows
                else:
                    if not url:
                        raise Exception("HTTP API 场景未配置有效的请求 URL")
                    body_data = None
                    json_data = None
                    if body_raw:
                        try:
                            json_data = json.loads(body_raw)
                        except Exception:
                            body_data = body_raw
                    resp = requests.request(method, url, headers=headers, data=body_data, json=json_data, timeout=30)
                    res_json = resp.json()
                
                    extracted = res_json
                    if data_path:
                        for p in data_path.split("."):
                            if isinstance(extracted, dict) and p in extracted:
                                extracted = extracted[p]
                            elif isinstance(extracted, list) and p.isdigit():
                                idx = int(p)
                                if 0 <= idx < len(extracted):
                                    extracted = extracted[idx]
                    elif isinstance(res_json, dict) and "data" in res_json and isinstance(res_json["data"], dict) and "data" in res_json["data"]:
                        # 兼容马帮等 API 自动下钻 data.data 节点
                        extracted = res_json["data"]["data"]
                                
                if isinstance(extracted, dict):
                    rows = [extracted]
                elif isinstance(extracted, list):
                    rows = []
                    for item in extracted:
                        if isinstance(item, dict):
                            wh_list = item.get("warehouseList") or item.get("warehouse") or item.get("warehouse_list") or item.get("warehouses")
                            if isinstance(wh_list, list) and len(wh_list) > 0:
                                stock_sku = item.get("stockSku") or item.get("stock_sku") or item.get("sku") or ""
                                grid_code = item.get("gridCode") or item.get("grid_code") or ""
                                for wh in wh_list:
                                    if isinstance(wh, dict):
                                        flat_item = dict(item)
                                        flat_item.pop("warehouseList", None)
                                        flat_item.pop("warehouse", None)
                                        flat_item.pop("warehouse_list", None)
                                        flat_item.pop("warehouses", None)
                                        flat_item.update(wh)
                                        flat_item["stockSku"] = stock_sku
                                        flat_item["gridCode"] = wh.get("gridCode") or grid_code
                                        wh_id = wh.get("warehouseId") or wh.get("warehouse_id") or ""
                                        flat_item["stock_key"] = f"{wh_id}-{stock_sku}" if wh_id and stock_sku else stock_sku
                                        rows.append(flat_item)
                            else:
                                rows.append(item)
                else:
                    rows = [{"val": str(extracted)}]

                # 自动提取增量更新字段的最大值，更新 last_incremental_time
                if incremental_field and rows:
                    max_time_val = None
                    # 常见时间字段候选列表（如果配置的 incremental_field 是 updateTimeStart 等请求参数名，自动降级兼容返回字段）
                    candidate_fields = [incremental_field, "updateTime", "update_time", "operTime", "createDate", "paidTime", "created_at", "timestamp", "time"]
                    
                    for r in rows:
                        val = None
                        for field_name in candidate_fields:
                            if field_name in r and r[field_name] is not None:
                                val = r[field_name]
                                break
                        if val is not None:
                            val_str = str(val).strip()
                            if not max_time_val or val_str > max_time_val:
                                max_time_val = val_str
                    if max_time_val:
                        # 如果是时间戳，统一转为标准 YYYY-MM-DD HH:mm:ss 存储
                        clean_time = max_time_val
                        if max_time_val.isdigit():
                            ts = int(max_time_val)
                            if len(max_time_val) == 13:
                                ts = ts / 1000.0
                            clean_time = datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
                        try:
                            from app_db import get_db
                            conn_db = get_db()
                            cursor_db = conn_db.cursor()
                            cursor_db.execute("UPDATE scenarios SET last_incremental_time = ? WHERE name = ?", (clean_time, name))
                            conn_db.commit()
                            conn_db.close()
                            logger.info(f"场景 [{name}] 更新增量基准时间为: {clean_time}")
                        except Exception as ex:
                            logger.error(f"场景 [{name}] 更新增量时间失败: {ex}")
                    
            elif data_source == "none":
                # 无数据源模式：纯定时触发纯脚本/网页自动化，无需拉取外部数据或解析单号
                rows = [{"order_key": f"TASK_{int(time.time())}", "task_name": name}]
            elif data_source == "manual":
                import re
                raw_text = scenario.get("manual_orders_text") or ""
                lines = [item.strip() for item in re.split(r'[\r\n,]+', raw_text) if item.strip()]
                rows = [{"订单号": item} for item in lines]
            else:
                # 默认 mysql 数据源
                sql = scenario.get("sql_text") or scenario.get("sql")
                if not sql:
                    raise Exception("MySQL 场景未配置有效的 SQL 语句")
                ds_id = scenario.get("datasource_id")
                rows = DBManager.fetch_all(sql, datasource_id=ds_id)
        except Exception as e:
            logger.error(f"场景 [{name}] 拉取数据失败: {e}")
            return {"scenario": name, "total": 0, "processed": 0, "status": "ERROR", "message": str(e)}

        actions_json = scenario.get("actions_json")
        if isinstance(actions_json, str):
            actions = json.loads(actions_json)
        else:
            actions = scenario.get("actions", [])

        order_key_field = scenario.get("order_key_field", "订单号")

        logger.info(f"场景 [{name}] 查出 {len(rows)} 条符合条件的数据")

        # 防重机制判定：可根据场景配置 dedup_mode ("water_level" 或 "standard")，若为库存预警场景默认走动态水位解锁判定
        dedup_mode = scenario.get("dedup_mode", "water_level")
        is_stock_scenario = (dedup_mode == "water_level") or any("stockSku" in r or "stock_key" in r for r in rows)
        if is_stock_scenario and dedup_mode != "standard":
            from app_db import get_db
            conn = get_db()
            cursor = conn.cursor()
            
            # 读取设置的水位阈值限制与指定目标仓库列表
            threshold = int(scenario.get("stock_threshold", 10))
            raw_target_wh = scenario.get("target_warehouses") or ""
            target_warehouses = [w.strip() for w in raw_target_wh.replace("，", ",").split(",") if w.strip()]

            # 1. 检查物理仓与逻辑仓映射配置 (如果有配置且处于启用状态，按物理仓对应的逻辑仓合并同 SKU 库存)
            cursor.execute(
                "SELECT physical_name, logical_warehouses FROM physical_warehouse_mappings WHERE (status = 1 OR status IS NULL) AND (scenario_name = '' OR scenario_name = ?)",
                (name,)
            )
            pw_rows = cursor.fetchall()
            if pw_rows:
                logical_to_physical = {}
                for pw in pw_rows:
                    p_name = pw[0].strip()
                    logicals = [w.strip() for w in (pw[1] or "").replace("，", ",").split(",") if w.strip()]
                    for lw in logicals:
                        logical_to_physical[lw] = p_name

                grouped_rows = {}
                for row in rows:
                    wh_id = str(row.get("warehouseId") or row.get("warehouse_id") or "").strip()
                    wh_name = str(row.get("warehouseName") or row.get("warehouse_name") or "").strip()
                    sku = str(row.get("stockSku") or row.get("stock_sku") or "").strip()

                    # 尝试匹配映射的物理仓
                    target_p_name = None
                    if wh_name in logical_to_physical:
                        target_p_name = logical_to_physical[wh_name]
                    elif wh_id in logical_to_physical:
                        target_p_name = logical_to_physical[wh_id]
                    else:
                        for lw_key, p_val in logical_to_physical.items():
                            if lw_key and (lw_key in wh_name or lw_key == wh_id):
                                target_p_name = p_val
                                break

                    final_wh_name = target_p_name if target_p_name else wh_name
                    group_key = (final_wh_name, sku)

                    if group_key not in grouped_rows:
                        grouped_rows[group_key] = {
                            "base_row": dict(row),
                            "items": []
                        }
                    grouped_rows[group_key]["items"].append(row)

                num_fields = [
                    "stockQuantity",
                    "availableStockQuantity",
                    "waitingQuantity",
                    "roadQuantity",
                    "hwc_in_transit_quantity",
                    "allotShippingQuantity",
                    "shippingQuantity",
                    "processWaitingQuantity",
                    "logisticsWaitingQuantity",
                    "allocationWaitingQuantity",
                    "manualOutboundQuantity",
                    "manualInboundQuantity",
                    "processingQuantity",
                    "fbaWaitingQuantity",
                    "transfer_warehouse_quantity"
                ]

                rolled_rows = []
                for (final_wh_name, sku), g_data in grouped_rows.items():
                    r = dict(g_data["base_row"])
                    items = g_data["items"]
                    
                    sums = {field: 0 for field in num_fields}
                    logical_names = []

                    for item in items:
                        for field in num_fields:
                            val = item.get(field)
                            if val is not None:
                                try:
                                    sums[field] += int(float(str(val).strip()))
                                except Exception:
                                    pass

                        l_name = item.get("warehouseName") or item.get("warehouse_name") or ""
                        if l_name and l_name not in logical_names:
                            logical_names.append(l_name)

                    # 容错处理：如果 availableStockQuantity 为空，尝试用 stockQuantity
                    if "availableStockQuantity" in r or "stockQuantity" in r:
                        if sums["availableStockQuantity"] == 0 and sums["stockQuantity"] > 0 and items and items[0].get("availableStockQuantity") is None:
                            sums["availableStockQuantity"] = sums["stockQuantity"]

                    for field in num_fields:
                        if field in r or sums[field] > 0 or field in ("availableStockQuantity", "stockQuantity", "waitingQuantity"):
                            r[field] = sums[field]

                    r["warehouseName"] = final_wh_name
                    r["warehouse_name"] = final_wh_name
                    r["warehouseId"] = final_wh_name
                    r["warehouse_id"] = final_wh_name
                    r["stock_key"] = f"{final_wh_name}-{sku}"
                    if len(logical_names) > 1:
                        r["subLogicalWarehouses"] = ", ".join(logical_names)
                    rolled_rows.append(r)

                rows = rolled_rows

            unprocessed = []
            for row in rows:
                stock_key = str(row.get("stock_key") or row.get("stockSku") or "")
                wh_id = str(row.get("warehouseId") or row.get("warehouse_id") or "")
                wh_name = str(row.get("warehouseName") or row.get("warehouse_name") or "")
                sku = str(row.get("stockSku") or row.get("stock_sku") or "")

                # 如果配置了指定目标仓库列表，则非目标仓库跳过处理
                if target_warehouses:
                    check_wh_names = [wh_name, wh_id]
                    sub_whs = row.get("subLogicalWarehouses")
                    if sub_whs:
                        check_wh_names.extend([s.strip() for s in str(sub_whs).split(",") if s.strip()])

                    matched_wh = False
                    for tw in target_warehouses:
                        for c_name in check_wh_names:
                            if tw and c_name and (tw in c_name or c_name in tw or tw == c_name):
                                matched_wh = True
                                break
                        if matched_wh:
                            break

                    if not matched_wh:
                        continue
                
                # 取得可用库存/物理库存
                avail_qty = row.get("availableStockQuantity")
                if avail_qty is None:
                    avail_qty = row.get("stockQuantity", 0)
                else:
                    avail_qty = int(avail_qty)
                    
                # 查询当前仓库+SKU的在库告警状态与静音开关
                cursor.execute(
                    "SELECT is_alerted, last_stock, mute_alert FROM stock_water_level_state WHERE scenario_name = ? AND stock_key = ?",
                    (name, stock_key)
                )
                state_record = cursor.fetchone()
                mute_alert = int(state_record[2]) if (state_record and len(state_record) > 2 and state_record[2] is not None) else 0

                if mute_alert == 1:
                    # 开启了屏蔽/静音开关：不触发提醒，仅刷新最新库存
                    if state_record:
                        cursor.execute(
                            "UPDATE stock_water_level_state SET last_stock = ?, warehouse_name = ?, updated_at = CURRENT_TIMESTAMP WHERE scenario_name = ? AND stock_key = ?",
                            (avail_qty, wh_name, name, stock_key)
                        )
                elif avail_qty < threshold:
                    # 持续低于水位且未静音：加入推送列表，并记录/更新锁定状态与最新库存
                    unprocessed.append((stock_key, row))
                    if state_record:
                        cursor.execute(
                            "UPDATE stock_water_level_state SET is_alerted = 1, last_stock = ?, warehouse_name = ?, updated_at = CURRENT_TIMESTAMP WHERE scenario_name = ? AND stock_key = ?",
                            (avail_qty, wh_name, name, stock_key)
                        )
                    else:
                        cursor.execute(
                            "INSERT INTO stock_water_level_state (scenario_name, stock_key, warehouse_id, warehouse_name, stock_sku, is_alerted, last_stock, mute_alert, updated_at) VALUES (?, ?, ?, ?, ?, 1, ?, 0, CURRENT_TIMESTAMP)",
                            (name, stock_key, wh_id, wh_name, sku, avail_qty)
                        )
                else:
                    # 库存恢复到水位阈值及以上 (补货完成)：不推送消息轰炸，且自动重置解锁状态！
                    if state_record and state_record[0] == 1:
                        logger.info(f"🎉 SKU [{stock_key}] 库存已恢复至 {avail_qty} (>= {threshold})，解封重置状态！")
                        cursor.execute(
                            "UPDATE stock_water_level_state SET is_alerted = 0, last_stock = ?, warehouse_name = ?, updated_at = CURRENT_TIMESTAMP WHERE scenario_name = ? AND stock_key = ?",
                            (avail_qty, wh_name, name, stock_key)
                        )
            conn.commit()
            conn.close()
        else:
            # 1. 过滤出本次查询中未处理过的增量订单/数据项
            unprocessed = []
            for row in rows:
                order_key = str(row.get(order_key_field) or row.get("stock_key") or row.get("platformOrderId") or row.get("order_sn") or row.get("id") or list(row.values())[0])
                if not self.dedup_manager.is_processed(name, order_key):
                    unprocessed.append((order_key, row))

        if not unprocessed:
            logger.info(f"场景 [{name}] 无新增未处理订单。")
            ActionHandler.log_execution(
                scenario_name=name,
                order_key="CHECK_NO_NEW",
                status="SUCCESS",
                action_type="scheduled_check",
                detail=f"计划任务自动扫描完成：共查出 {len(rows)} 条符合条件订单，无新增待处理单"
            )
            return {"scenario": name, "total": len(rows), "processed": 0, "status": "SUCCESS"}

        logger.info(f"场景 [{name}] 共有 {len(unprocessed)} 条增量待处理订单")
        processed_count = 0

        # 判断 Action 推送模式，默认开启批量汇总模式 (send_mode == 'batch' 或未显式设为 'single')
        send_mode = scenario.get("send_mode", "batch").lower()

        if send_mode == "single":
            # 模式 A: 逐笔推送模式
            for order_key, row in unprocessed:
                logger.info(f">> [逐条模式] 触发订单 [{order_key}] 场景 [{name}] Actions 执行...")
                all_success = True
                for action in actions:
                    success = ActionHandler.execute(action, row, scenario_name=name, order_key=order_key)
                    if not success:
                        all_success = False
                # 该订单所有 Action 执行成功，标记防重（若为动态水位锁或无数据源纯脚本场景则跳过全局 json 防重文件记录）
                if all_success:
                    if (not is_stock_scenario or dedup_mode == "standard") and dedup_mode != "none" and data_source != "none":
                        shop_name = str(row.get("店铺") or row.get("warehouseName") or row.get("warehouse_name") or row.get("店铺名称") or row.get("shopName") or "")
                        user_name = ActionHandler.get_shop_user_mapping(shop_name).get("user_name", "") if shop_name else ""
                        order_created_at = str(row.get("创建时间") or row.get("createDate") or row.get("create_time") or row.get("paidTime") or "")
                        self.dedup_manager.mark_processed(name, order_key, shop_name=shop_name, user_name=user_name, created_at=order_created_at)
                    processed_count += 1
        else:
            # 模式 B: 批量汇总模式 (飞书卡片批量 + API/网页自动化逐单)
            logger.info(f">> [批量汇总模式] 触发场景 [{name}] {len(unprocessed)} 条订单打包处理...")
            unprocessed_rows = [item[1] for item in unprocessed]

            feishu_actions = [a for a in actions if a.get("type", "").lower() == "feishu"]
            web_batch_actions = [a for a in actions if a.get("type", "").lower() in ("web_automation", "web") and a.get("batch_mode") is True]
            single_actions = [a for a in actions if a not in feishu_actions and a not in web_batch_actions]

            # 1. 优先处理飞书批量汇总
            feishu_success = True
            if feishu_actions:
                for action in feishu_actions:
                    res, detail = ActionHandler.send_feishu_batch(action, unprocessed_rows, scenario_name=name)
                    if not res:
                        feishu_success = False

            # 2. 处理网页批量自动化 Action
            web_batch_success = True
            if web_batch_actions:
                for action in web_batch_actions:
                    res, detail = ActionHandler.run_web_automation_batch(action, unprocessed_rows, scenario_name=name)
                    ActionHandler.log_execution(
                        scenario_name=name,
                        order_key=f"WEB_BATCH_{len(unprocessed)}_ORDERS",
                        status="SUCCESS" if res else "FAILED",
                        action_type="web_automation_batch",
                        detail=detail
                    )
                    if not res:
                        web_batch_success = False

            # 3. 逐单处理单笔 Action (API / 普通逐单网页自动化)，并实时记录防重
            for order_key, row in unprocessed:
                # 若网页批量自动化尝试失败/未找到记录/超选终止，则此订单不纳入防重文件
                if row.get("_web_batch_failed") is True:
                    logger.warning(f"订单 [{order_key}] 因网页批量自动化执行异常/零记录/超选拦截，跳过防重标记！")
                    continue

                other_success = True
                if single_actions:
                    for action in single_actions:
                        success = ActionHandler.execute(action, row, scenario_name=name, order_key=order_key)
                        if not success:
                            other_success = False

                # 最终成功判断
                is_final_success = feishu_success and web_batch_success and other_success

                if is_final_success:
                    if (not is_stock_scenario or dedup_mode == "standard") and dedup_mode != "none" and data_source != "none":
                        shop_name = str(row.get("店铺") or row.get("warehouseName") or row.get("warehouse_name") or row.get("店铺名称") or row.get("shopName") or "")
                        user_name = ActionHandler.get_shop_user_mapping(shop_name).get("user_name", "") if shop_name else ""
                        order_created_at = str(row.get("创建时间") or row.get("createDate") or row.get("create_time") or row.get("paidTime") or "")
                        self.dedup_manager.mark_processed(name, order_key, shop_name=shop_name, user_name=user_name, created_at=order_created_at)
                    processed_count += 1

            if feishu_actions and feishu_success:
                ActionHandler.log_execution(
                    scenario_name=name,
                    order_key=f"BATCH_{len(unprocessed)}_ORDERS",
                    status="SUCCESS",
                    action_type="feishu_batch",
                    detail=f"成功批量发送 {len(unprocessed)} 条订单并生成 Excel 报表"
                )

        return {"scenario": name, "total": len(rows), "processed": processed_count, "status": "SUCCESS"}

    def should_run_scenario(self, sc: Dict[str, Any], current_time: float) -> bool:
        sc_id = sc.get("id")
        cron_expr = (sc.get("cron_expr") or "").strip()
        last_run = self.scenario_last_run.get(sc_id, 0)

        # 如果没有配置自定义 Cron，使用默认轮询逻辑（每次主循环触发）
        if not cron_expr:
            return True

        try:
            from croniter import croniter
            import datetime
            # 校验并匹配 cron
            if not croniter.is_valid(cron_expr):
                logger.warning(f"场景 [{sc.get('name')}] 配置的 Cron 表达式无效: {cron_expr}，降级为正常轮询")
                return True

            # 首次启动未运行过，立即运行一次并记录基准点
            if last_run == 0:
                return True

            last_dt = datetime.datetime.fromtimestamp(last_run)
            iter_cron = croniter(cron_expr, last_dt)
            next_dt = iter_cron.get_next(datetime.datetime)
            next_timestamp = next_dt.timestamp()

            # 如果当前时间达到了或超过了下一次调度时间
            if current_time >= next_timestamp:
                return True
            return False
        except Exception as e:
            logger.error(f"校验场景 [{sc.get('name')}] Cron 时间调度异常: {e}")
            return True

    def run_all_enabled(self) -> List[Dict[str, Any]]:
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM scenarios WHERE enabled = 1")
        scenarios = [dict(r) for r in cursor.fetchall()]
        conn.close()

        results = []
        now_ts = time.time()
        for sc in scenarios:
            if self.should_run_scenario(sc, now_ts):
                res = self.run_scenario(sc)
                self.scenario_last_run[sc.get("id")] = now_ts
                results.append(res)
        return results

    def start_loop(self):
        logger.info("=== 订单监控引擎已启动，准备定期循环执行 ===")
        while True:
            try:
                # 动态获取当前设置的轮询间隔
                conn = get_db()
                cursor = conn.cursor()
                cursor.execute("SELECT value FROM sys_configs WHERE key = 'interval_seconds'")
                row = cursor.fetchone()
                conn.close()
                interval = int(row['value']) if row else 60

                self.run_all_enabled()
            except Exception as e:
                logger.error(f"监控主轮询发生未知错误: {e}")
                interval = 60
            time.sleep(interval)

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format='%(asctime)s [%(levelname)s] %(name)s - %(message)s')
    engine = OrderMonitorEngine()
    engine.run_all_enabled()

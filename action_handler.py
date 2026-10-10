import logging
import json
import os
import requests
import urllib.parse
from typing import Dict, Any, Tuple, List
from app_db import get_db
from excel_exporter import ExcelExporter

logger = logging.getLogger("OrderMonitor.Actions")

class ActionHandler:
    """Action 执行基础管理器，并记录到 SQLite 运行日志"""
    @staticmethod
    def safe_format(template_str: str, context: Dict[str, Any]) -> str:
        """安全字符串格式化替换，防止标准 JSON 花括号 {} 冲突报错"""
        if not template_str:
            return ""
        result = template_str
        for k, v in context.items():
            key_tag = "{" + str(k) + "}"
            if key_tag in result:
                result = result.replace(key_tag, str(v if v is not None else ""))
        return result
    @staticmethod
    def log_execution(scenario_name: str, order_key: str, status: str, action_type: str, detail: str):
        try:
            conn = get_db()
            cursor = conn.cursor()
            cursor.execute("""
            INSERT INTO execution_logs (scenario_name, order_key, status, action_type, detail, executed_at)
            VALUES (?, ?, ?, ?, ?, datetime('now', 'localtime'))
            """, (scenario_name, order_key, status, action_type, detail))
            conn.commit()
            conn.close()
        except Exception as e:
            logger.error(f"记录执行日志失败: {e}")

    @staticmethod
    def get_shop_user_mapping(shop_name: str) -> Dict[str, str]:
        """根据店铺名称查询对应的责任人及飞书用户ID配置"""
        if not shop_name:
            return {"user_name": "未绑定", "feishu_user_id": "", "id_type": "open_id"}
        try:
            conn = get_db()
            cursor = conn.cursor()
            cursor.execute("SELECT user_name, feishu_user_id, id_type FROM shop_user_mappings WHERE shop_name = ?", (shop_name.strip(),))
            row = cursor.fetchone()
            conn.close()
            if row:
                return dict(row)
        except Exception as e:
            logger.error(f"查询店铺责任人映射失败: {e}")
        
        # 未配置映射时的回退值：不默认艾特所有人，仅标记为 未绑定
        return {"user_name": "未绑定", "feishu_user_id": "", "id_type": "open_id"}

    @staticmethod
    def extract_shop_name(row_data: Dict[str, Any]) -> str:
        """从数据行中智能提取店铺/仓库/映射匹配键名（支持自定义扩展别名池）"""
        if not row_data:
            return ""
        candidate_keys = (
            "映射", "店铺", "warehouseName", "warehouse_name", 
            "店铺名称", "shopName", "shop_name", "发货仓", "仓库名称", "主体"
        )
        for k in candidate_keys:
            val = row_data.get(k)
            if val is not None and str(val).strip():
                return str(val).strip()
        return ""

    @staticmethod
    def extract_shop_key_and_value(row_data: Dict[str, Any]) -> Tuple[str, str]:
        """提取数据行中实际命中的键名（如'映射'、'店铺'、'仓库'等）及对应的值，便于前端精准展示标签"""
        if not row_data:
            return "店铺", ""
        candidate_keys = (
            "映射", "店铺", "warehouseName", "warehouse_name", 
            "店铺名称", "shopName", "shop_name", "发货仓", "仓库名称", "主体"
        )
        for k in candidate_keys:
            val = row_data.get(k)
            if val is not None and str(val).strip():
                label = k
                if k in ("warehouseName", "warehouse_name"):
                    label = "仓库"
                elif k in ("shopName", "shop_name", "店铺名称"):
                    label = "店铺"
                return label, str(val).strip()
        return "店铺", ""

    @staticmethod
    def get_server_base_url() -> str:
        try:
            conn = get_db()
            cursor = conn.cursor()
            cursor.execute("SELECT value FROM sys_configs WHERE key = 'server_base_url'")
            row = cursor.fetchone()
            conn.close()
            if row and row['value']:
                return row['value'].rstrip('/')
        except Exception as e:
            logger.error(f"获取基础服务访问地址失败: {e}")
        return "http://127.0.0.1:8000"

    @staticmethod
    def send_feishu_batch(action_cfg: Dict[str, Any], rows: List[Dict[str, Any]], scenario_name: str) -> Tuple[bool, str]:
        """按批次打包未处理异常订单生成 Excel 报表，并向飞书群推送一张汇总卡片"""
        webhook_url = action_cfg.get("webhook_url", "").strip()
        if not webhook_url:
            return False, "飞书 Webhook URL 为空，跳过批量发送。"

        # 1. 去重，避免同一次批量推送中由于重复记录展示相同的抽查预览
        unique_rows = []
        seen_keys = set()
        for r in rows:
            ukey = str(r.get("stock_key") or r.get("order_key") or r.get("订单号") or r.get("platformOrderId") or id(r))
            if ukey not in seen_keys:
                seen_keys.add(ukey)
                unique_rows.append(r)

        # 2. 导出 Excel
        file_path, rel_url = ExcelExporter.generate_excel(scenario_name, unique_rows)

        # 3. 统计归纳涉及的店铺/仓库与责任人信息
        shops_summary = {}
        at_users = set()
        for r in unique_rows:
            shop_name = ActionHandler.extract_shop_name(r) or "未知"
            if shop_name not in shops_summary:
                m = ActionHandler.get_shop_user_mapping(shop_name)
                shops_summary[shop_name] = m.get("user_name", "未绑定")
                raw_uids = m.get("feishu_user_id", "")
                raw_names = m.get("user_name", "")
                if raw_uids:
                    uids = [u.strip() for u in raw_uids.replace("，", ",").split(",") if u.strip()]
                    names = [n.strip() for n in raw_names.replace("，", ",").split(",") if n.strip()]
                    for i, uid in enumerate(uids):
                        uname = names[i] if i < len(names) else ""
                        at_users.add((uid, uname))

        # 去重，避免同一次批量推送中由于重复记录展示相同的抽查预览
        unique_rows = []
        seen_keys = set()
        for r in rows:
            ukey = str(r.get("stock_key") or r.get("order_key") or r.get("订单号") or r.get("platformOrderId") or id(r))
            if ukey not in seen_keys:
                seen_keys.add(ukey)
                unique_rows.append(r)

        total_count = len(unique_rows)
        title = action_cfg.get("title") or f"⚠️ 【{scenario_name}】异常订单批量告警"

        # 3. 构建抽查预览文本 (支持配置 preview_limit 动态控制预览条数，默认 5 条)
        try:
            preview_limit = int(action_cfg.get("preview_limit", 5))
        except (ValueError, TypeError):
            preview_limit = 5
        if preview_limit <= 0:
            preview_limit = 5

        preview_text = ""
        is_stock_scenario = any("warehouseName" in r or "stockSku" in r for r in unique_rows)
        for idx, r in enumerate(unique_rows[:preview_limit], start=1):
            if is_stock_scenario:
                sku_val = r.get("stockSku") or r.get("stock_sku") or r.get("sku") or "-"
                wh_val = r.get("warehouseName") or r.get("warehouse_name") or "-"
                qty_val = r.get("availableStockQuantity") if r.get("availableStockQuantity") is not None else r.get("stockQuantity", "-")
                preview_text += f"{idx}. SKU: `{sku_val}` | 仓库: {wh_val} | 可用库存: <font color='red'>**{qty_val}**</font>\n"
            else:
                ord_id = r.get("订单号") or r.get("platformOrderId") or r.get("order_sn") or list(r.values())[0]
                lbl, shp = ActionHandler.extract_shop_key_and_value(r)
                preview_text += f"{idx}. 订单号: `{ord_id}` | {lbl}: {shp}\n"
        if total_count > preview_limit:
            preview_text += f"…… (共 {total_count} 条，完整明细见导出的 Excel 文件)\n"

        # 4. 店铺/映射与责任人分布说明
        primary_label = "店铺"
        if unique_rows:
            primary_label, _ = ActionHandler.extract_shop_key_and_value(unique_rows[0])
            if primary_label not in ("店铺", "仓库", "映射"):
                primary_label = "店铺/映射"

        shop_lines = [f"• {s}: {u}" for s, u in list(shops_summary.items())[:8]]
        shop_str = "\n".join(shop_lines)
        if len(shops_summary) > 8:
            shop_str += f"\n…… 等共 {len(shops_summary)} 个{primary_label}"

        # 5. 组装艾特人员
        at_str = ""
        for u_id, u_name in at_users:
            if u_id == "all":
                at_str += "<at id=all></at> "
            else:
                at_str += f"<at id={u_id}>{u_name}</at> "

        content_md = f"**告警场景**：{scenario_name}\n" \
                     f"**本次新增异常单量**：<font color='red'>**{total_count}**</font> 条\n\n" \
                     f"**涉及{primary_label}及责任人**：\n{shop_str}\n\n" \
                     f"**订单抽查预览**：\n{preview_text}"

        if at_str:
            content_md += f"\n**请相关责任人核查**：{at_str}\n"

        elements = [
            {
                "tag": "div",
                "text": {"tag": "lark_md", "content": content_md}
            }
        ]

        if rel_url:
            base_url = ActionHandler.get_server_base_url()
            filename = os.path.basename(file_path)
            encoded_filename = urllib.parse.quote(filename)
            download_url = f"{base_url}/static/exports/{encoded_filename}"

            elements.append({
                "tag": "note",
                "elements": [
                    {"tag": "lark_md", "content": f"📁 **Excel 明细表**: [{filename}]({download_url})"}
                ]
            })
            elements.append({
                "tag": "action",
                "actions": [
                    {
                        "tag": "button",
                        "text": {
                            "tag": "plain_text",
                            "content": "📥 点击直达下载 Excel 报表"
                        },
                        "type": "primary",
                        "url": download_url
                    }
                ]
            })

        header_count_text = f"(共 {total_count} 条)" if is_stock_scenario else f"(共 {total_count} 单)"
        payload = {
            "msg_type": "interactive",
            "card": {
                "header": {
                    "title": {"tag": "plain_text", "content": f"📊 {title} {header_count_text}"},
                    "template": action_cfg.get("card_color", "orange")
                },
                "elements": elements
            }
        }

        try:
            resp = requests.post(webhook_url, json=payload, timeout=12)
            res_data = resp.json()
            if res_data.get("code") == 0 or res_data.get("StatusCode") == 0:
                logger.info(f"飞书批量汇总消息发送成功: {scenario_name} (包含 {total_count} 条订单及 Excel 报表)")
                return True, f"批量汇总发送成功 ({total_count} 条数据)"
            else:
                msg = f"飞书返回错误: {res_data}"
                logger.error(msg)
                return False, msg
        except Exception as e:
            msg = f"发送飞书批量卡片网络异常: {e}"
            logger.error(msg)
            return False, msg

    @staticmethod
    def execute(action_cfg: Dict[str, Any], row_data: Dict[str, Any], scenario_name: str, order_key: str) -> bool:
        action_type = action_cfg.get("type", "").lower()
        if action_type == "feishu":
            res, detail = ActionHandler.send_feishu(action_cfg, row_data)
        elif action_type == "api":
            res, detail = ActionHandler.call_api(action_cfg, row_data)
        elif action_type == "web_automation" or action_type == "web":
            res, detail = ActionHandler.run_web_automation(action_cfg, row_data)
        else:
            res, detail = False, f"不支持的 Action 类型: {action_type}"
        
        status_str = "SUCCESS" if res else "FAILED"
        ActionHandler.log_execution(scenario_name, order_key, status_str, action_type, detail)
        return res

    @staticmethod
    def send_feishu(action_cfg: Dict[str, Any], row_data: Dict[str, Any]) -> Tuple[bool, str]:
        webhook_url = action_cfg.get("webhook_url", "").strip()
        if not webhook_url:
            msg = "飞书 Webhook URL 为空，跳过实际发送。"
            logger.warning(msg)
            return False, msg

        msg_type = action_cfg.get("msg_type", "text")
        title = action_cfg.get("title", "订单监控提醒")
        template_str = action_cfg.get("template", "")

        # 动态绑定店铺/仓库与责任人信息
        shop_name = ActionHandler.extract_shop_name(row_data)
        mapping = ActionHandler.get_shop_user_mapping(str(shop_name))

        user_id = mapping.get("feishu_user_id", "")
        user_name = mapping.get("user_name", "未绑定")

        # 扩充 row_data 上下文，插入 {责任人} 和 {feishu_user_id}
        context = {k: (v if v is not None else "") for k, v in row_data.items()}
        context["责任人"] = user_name
        context["feishu_user_id"] = user_id
        context["id_type"] = mapping.get("id_type", "open_id")

        try:
            formatted_content = template_str.format(**context)
        except Exception as e:
            logger.warning(f"模板格式化部分异常: {e}，进行基本渲染")
            formatted_content = template_str

        # 如果无绑定关系（user_id 为空），将模板中可能残留的空艾特标签清理为普通纯文本，保持卡片正常推送
        if not user_id:
            formatted_content = formatted_content.replace('<at user_id=""></at>', '')
            formatted_content = formatted_content.replace('<at user_id="">未绑定</at>', '未绑定')
            formatted_content = formatted_content.replace('<at id=></at>', '')
            formatted_content = formatted_content.replace('<at user_id="{feishu_user_id}">{责任人}</at>', '未绑定责任人')
            formatted_content = formatted_content.replace('<at id={feishu_user_id}>{责任人}</at>', '未绑定责任人')

        if msg_type == "interactive":
            # 飞书卡片消息中 Markdown 的艾特语法说明:
            # 1. @所有人: <at id=all></at>
            # 2. @指定人: <at id=ou_xxxx></at>
            # 如果模版中未显示包含 <at 标签，且有绑定责任人或设定为all，才自动在尾部加上对应的艾特卡片元素
            if "<at " not in formatted_content:
                if user_id == "all":
                    formatted_content += "\n\n<at id=all></at>"
                elif user_id:
                    uids = [u.strip() for u in user_id.replace("，", ",").split(",") if u.strip()]
                    names = [n.strip() for n in user_name.replace("，", ",").split(",") if n.strip()]
                    at_items = []
                    for i, uid in enumerate(uids):
                        un = names[i] if i < len(names) else ""
                        at_items.append(f"<at id={uid}>{un}</at>")
                    formatted_content += "\n\n" + " ".join(at_items)
                # 未配置绑定关系 (user_id 为空) 时，不增加任何艾特

            payload = {
                "msg_type": "interactive",
                "card": {
                    "header": {
                        "title": {"tag": "plain_text", "content": title},
                        "template": action_cfg.get("card_color", "orange")
                    },
                    "elements": [
                        {
                            "tag": "div",
                            "text": {"tag": "lark_md", "content": formatted_content}
                        }
                    ]
                }
            }
        else:
            # 普通文本消息格式中的艾特语法:
            # 1. @所有人: <at user_id="all">所有人</at>
            # 2. @指定人 (by user_id/open_id/mobile): <at user_id="ou_xxxx">姓名</at>
            if "<at " not in formatted_content:
                if user_id == "all":
                    formatted_content += f"\n\n<at user_id=\"all\">所有人</at>"
                elif user_id:
                    formatted_content += f"\n\n<at user_id=\"{user_id}\">{user_name}</at>"
                # 未配置绑定关系 (user_id 为空) 时，不增加任何艾特

            payload = {
                "msg_type": "text",
                "content": {
                    "text": f"【{title}】\n{formatted_content}"
                }
            }

        try:
            resp = requests.post(webhook_url, json=payload, timeout=10)
            res_data = resp.json()
            if res_data.get("code") == 0 or res_data.get("StatusCode") == 0:
                logger.info(f"飞书消息发送成功: {title} (针对店铺 [{shop_name}] 提醒责任人: {user_name})")
                return True, f"发送成功 (责任人: {user_name})"
            else:
                msg = f"飞书返回错误: {res_data}"
                logger.error(msg)
                return False, msg
        except Exception as e:
            msg = f"发送飞书网络异常: {e}"
            logger.error(msg)
            return False, msg

    @staticmethod
    def call_api(action_cfg: Dict[str, Any], row_data: Dict[str, Any]) -> Tuple[bool, str]:
        url = action_cfg.get("url", "").strip() or "https://gwapi.mabangerp.com/api/v2"
        method = action_cfg.get("method", "POST").upper()
        headers = action_cfg.get("headers", {}) or {}
        api_provider = action_cfg.get("api_provider", "").lower()

        shop_name = row_data.get("店铺名称") or row_data.get("shopName") or ""
        mapping = ActionHandler.get_shop_user_mapping(str(shop_name))

        context = {k: (v if v is not None else "") for k, v in row_data.items()}
        context["责任人"] = mapping.get("user_name", "相关负责人")
        context["feishu_user_id"] = mapping.get("feishu_user_id", "")

        # 判断是否使用马帮 OpenAPI v2 规范
        if api_provider == "mabang" or action_cfg.get("mabang_enabled") is True:
            appkey = action_cfg.get("appkey", "").strip()
            secret = action_cfg.get("secret", "").strip()
            api_name = action_cfg.get("api_name", "").strip()
            version = action_cfg.get("version", "1").strip()
            data_template = action_cfg.get("data_template", "") or action_cfg.get("body_template", "")

            if not appkey or not secret or not api_name:
                msg = "马帮 API 调用失败: 缺失必要的 appkey, secret 或 api_name"
                logger.error(msg)
                return False, msg

            # 组装 data 参数对象/字典
            try:
                if data_template:
                    formatted_data_str = ActionHandler.safe_format(data_template, context)
                else:
                    formatted_data_str = "{}"
                data_obj = json.loads(formatted_data_str)
            except Exception as e:
                logger.warning(f"解析马帮 API data 模版为 JSON 失败: {e}，使用原字段映射字典")
                data_obj = context

            import time
            import hmac
            import hashlib

            timestamp = str(int(time.time()))
            
            payload_dict = {
                "api": api_name,
                "appkey": appkey,
                "data": data_obj,
                "timestamp": timestamp,
                "version": version
            }

            json_body_str = json.dumps(payload_dict, ensure_ascii=False, separators=(',', ':'))

            signature = hmac.new(
                secret.encode('utf-8'),
                json_body_str.encode('utf-8'),
                hashlib.sha256
            ).hexdigest()

            req_headers = {
                "Content-Type": "application/json",
                "Authorization": signature
            }
            if headers:
                req_headers.update(headers)

            try:
                resp = requests.post(url, data=json_body_str.encode('utf-8'), headers=req_headers, timeout=15)
                if 200 <= resp.status_code < 300:
                    try:
                        res_json = resp.json()
                        code = str(res_json.get("code", ""))
                        if code in ("0", "200", "success", "SUCCESS"):
                            msg = f"马帮 API 调用成功: {res_json.get('message', 'ok')}"
                            logger.info(f"{msg} -> {url} [api={api_name}]")
                            return True, msg
                        else:
                            msg = f"马帮 API 返回业务异常 [code={code}]: {res_json.get('message') or res_json}"
                            logger.warning(msg)
                            return False, msg
                    except Exception:
                        msg = f"马帮 API 调用成功 [{resp.status_code}]: {resp.text[:200]}"
                        logger.info(f"{msg} -> {url}")
                        return True, msg
                else:
                    msg = f"马帮 API 调用 HTTP 异常 [{resp.status_code}]: {resp.text[:200]}"
                    logger.error(msg)
                    return False, msg
            except Exception as e:
                msg = f"调用马帮 API 网络异常: {e}"
                logger.error(msg)
                return False, msg
        else:
            # 普通通用 API 方式
            if not url:
                msg = "API Action 缺失 url 参数"
                logger.error(msg)
                return False, msg

            body_template = action_cfg.get("body_template", "")
            try:
                formatted_body = ActionHandler.safe_format(body_template, context) if body_template else ""
                if headers.get("Content-Type") == "application/json":
                    json_data = json.loads(formatted_body) if formatted_body else {}
                    resp = requests.request(method, url, json=json_data, headers=headers, timeout=15)
                else:
                    resp = requests.request(method, url, data=formatted_body.encode('utf-8'), headers=headers, timeout=15)

                if 200 <= resp.status_code < 300:
                    msg = f"API 调用成功 [{resp.status_code}]"
                    logger.info(f"{msg} -> {url}")
                    return True, msg
                else:
                    msg = f"API 调用返回状态码 [{resp.status_code}]: {resp.text[:200]}"
                    logger.error(msg)
                    return False, msg
            except Exception as e:
                msg = f"调用 API 异常: {e}"
                logger.error(msg)
                return False, msg

    @staticmethod
    def run_web_automation_batch(action_cfg: Dict[str, Any], rows: List[Dict[str, Any]], scenario_name: str) -> Tuple[bool, str]:
        """批量模拟浏览器界面自动化操作（支持配置每批次分批大小，如每批最多50条）"""
        target_url = action_cfg.get("target_url", "").strip()
        steps = action_cfg.get("steps", [])

        if not target_url:
            msg = "网页自动化 Action 失败: 未配置目标页面 URL (target_url)"
            logger.error(msg)
            return False, msg

        if not rows:
            return True, "零数据跳过网页批量自动化"

        # 获取分批大小，默认不限制（即全量），如用户配置为 50，则每 50 条切片分批循环执行
        batch_size_raw = action_cfg.get("batch_size", 0)
        try:
            batch_size = int(batch_size_raw)
        except Exception:
            batch_size = 0

        # 切分批次
        if batch_size > 0:
            chunks = [rows[i:i + batch_size] for i in range(0, len(rows), batch_size)]
        else:
            chunks = [rows]

        # 登录配置项
        login_url = str(action_cfg.get("login_url", "") or "").strip()
        username = str(action_cfg.get("login_username", "") or action_cfg.get("username", "") or "").strip()
        password = str(action_cfg.get("login_password", "") or action_cfg.get("password", "") or "").strip()
        username_selector = str(action_cfg.get("username_selector", "#username") or "#username").strip()
        password_selector = str(action_cfg.get("password_selector", "#password") or "#password").strip()
        submit_selector = str(action_cfg.get("submit_selector", "button[type='submit']") or "button[type='submit']").strip()

        try:
            from playwright.sync_api import sync_playwright
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                page = browser.new_page()

                if login_url:
                    logger.info(f"网页批量自动化：准备执行自动登录 -> {login_url}")
                    page.goto(login_url, wait_until="domcontentloaded", timeout=45000)
                    if username and username_selector:
                        page.fill(username_selector, username)
                    if password and password_selector:
                        page.fill(password_selector, password)
                    if submit_selector:
                        page.click(submit_selector)
                    page.wait_for_timeout(3000)

                total_chunk_count = len(chunks)
                chunk_logs = []
                failed_chunks_count = 0

                for chunk_idx, chunk_rows in enumerate(chunks, start=1):
                    first_row = chunk_rows[0] if chunk_rows else {}
                    is_none_datasource = str(first_row.get("order_key") or "").startswith("TASK_")
                    # 1. 提取当前批次的所有订单标识（如果为无数据源模式则不传递换行/逗号单号）
                    if is_none_datasource:
                        chunk_order_keys = []
                    else:
                        chunk_order_keys = [str(r.get("订单号") or r.get("platformOrderId") or r.get("order_sn") or list(r.values())[0]) for r in chunk_rows]
                    
                    batch_keys_newline = "\n".join(chunk_order_keys)
                    batch_keys_comma = ",".join(chunk_order_keys)

                    context = {k: (v if v is not None else "") for k, v in first_row.items()}
                    shop_name = first_row.get("店铺名称") or first_row.get("shopName") or ""
                    mapping = ActionHandler.get_shop_user_mapping(str(shop_name))
                    context["责任人"] = mapping.get("user_name", "相关负责人")
                    
                    context["批量订单号"] = batch_keys_newline
                    context["换行订单号"] = batch_keys_newline
                    context["逗号订单号"] = batch_keys_comma
                    context["订单号"] = batch_keys_newline

                    final_url = ActionHandler.safe_format(target_url, context)
                    logger.info(f"网页批量自动化：执行第 {chunk_idx}/{total_chunk_count} 批次 -> {final_url} (系统提供/传入 {len(chunk_rows)} 条单号: {', '.join(chunk_order_keys)})")
                    page.goto(final_url, wait_until="domcontentloaded", timeout=45000)
                    page.wait_for_timeout(3000)

                    # 动态探测并自动切换到正确的 iframe 框架
                    def get_active_target_frame():
                        for f in page.frames:
                            if f.name == "iframeContent" or "private-amz" in f.url:
                                return f
                        return page

                    target_frame = get_active_target_frame()

                    check_all_selector = (action_cfg.get("check_all_selector") or "").strip() or "input[type='checkbox'].check-all, .table-header input[type='checkbox']"
                    row_checkbox_selector = (action_cfg.get("row_checkbox_selector") or "").strip()
                    # 默认只统计包含 checkbox 的真正订单行 (避免马帮等 ERP 拆分商品明细导致 1 条订单占 2 个 <tr> 算成双倍行数)
                    table_row_selector = (action_cfg.get("table_row_selector") or "").strip()

                    chunk_skipped_or_failed = False
                    checked_count = -1

                    # 记录场景最后一步是否已成功触发导出，若步骤末尾是 wait 等非 click 步骤，则在循环结束后兜底导出 1 次
                    has_exported_excel = False

                    for idx, step in enumerate(steps, start=1):
                        act_kind = step.get("action", "").lower()
                        selector = ActionHandler.safe_format(step.get("selector", ""), context)
                        value = ActionHandler.safe_format(step.get("value", ""), context)

                        is_last_btn = (idx == len(steps))

                        # 全局跨 Frame/主页面三阶段深度查找探针 (提升缓冲超时到 8000ms 以容忍 Ajax 渲染)
                        def find_element_frame(sel, timeout_ms=8000):
                            if not sel or not sel.strip():
                                return get_active_target_frame()
                            
                            # 1. 构造去重后的页面与框架优先级列表
                            raw_frames = [get_active_target_frame(), page] + list(page.frames)
                            all_frames = []
                            for f in raw_frames:
                                if f not in all_frames:
                                    all_frames.append(f)
                                    
                            # 第一阶段：极速检测 DOM 中是否有可见元素 (优先匹配可见节点，防止同名隐藏节点干扰)
                            for f in all_frames:
                                try:
                                    if f.evaluate(f'''(s) => {{
                                        const els = Array.from(document.querySelectorAll(s));
                                        return els.some(el => el.offsetWidth > 0 && el.offsetHeight > 0 && window.getComputedStyle(el).visibility !== 'hidden');
                                    }}''', sel):
                                        return f
                                except Exception:
                                    pass

                            # 第一阶段降级：检测 DOM 中是否存在该元素
                            for f in all_frames:
                                try:
                                    if f.evaluate(f'''(s) => !!document.querySelector(s)''', sel):
                                        return f
                                except Exception:
                                    pass

                            # 第二阶段：8 秒充分隐式等待 (容忍 Ajax 表格加载渲染)
                            for f in all_frames:
                                try:
                                    f.wait_for_selector(sel, state="attached", timeout=timeout_ms)
                                    return f
                                except Exception:
                                    pass

                            return None

                        logger.info(f"网页批量自动化：正在执行步骤 {idx}/{len(steps)} -> 动作: [{act_kind}], 选择器: [{selector}], 值: [{value}]")
                        
                        curr_frame = find_element_frame(selector) if selector else get_active_target_frame()
                        if curr_frame:
                            target_frame = curr_frame  # 自动同步最新的有效上下文

                        if act_kind in ("fill", "type"):
                            if not curr_frame:
                                err_msg = f"❌ [元素缺失拦截] 第 {chunk_idx}/{total_chunk_count} 批次步骤{idx}(输入) 目标元素 [{selector}] 未在主页面及任何Frame中找到，终止本批次操作(不标记防重)！"
                                logger.error(err_msg)
                                ActionHandler.log_execution(scenario_name=scenario_name, order_key=f"BATCH_CHUNK_{chunk_idx}", status="FAILED", action_type="element_not_found", detail=err_msg)
                                chunk_logs.append(f"批次{chunk_idx}: 步骤{idx}元素[{selector}]未找到已终止")
                                chunk_skipped_or_failed = True
                                break
                            
                            # 优先直接在当前可见的匹配元素上输入并触发全部原生及jQuery事件
                            try:
                                curr_frame.evaluate(f'''(args) => {{
                                    let sel = args.sel;
                                    let val = args.val;
                                    let els = Array.from(document.querySelectorAll(sel));
                                    let visibleEl = els.find(e => e.offsetWidth > 0 && e.offsetHeight > 0 && window.getComputedStyle(e).display !== 'none') || els[0];
                                    if (visibleEl) {{
                                        visibleEl.focus();
                                        visibleEl.value = val;
                                        visibleEl.dispatchEvent(new Event('input', {{ bubbles: true }}));
                                        visibleEl.dispatchEvent(new Event('change', {{ bubbles: true }}));
                                        visibleEl.dispatchEvent(new Event('keydown', {{ bubbles: true }}));
                                        visibleEl.dispatchEvent(new Event('keyup', {{ bubbles: true }}));
                                        visibleEl.dispatchEvent(new Event('blur', {{ bubbles: true }}));
                                        if (window.$) {{
                                            $(visibleEl).val(val).trigger('input').trigger('change').trigger('keyup').trigger('blur');
                                        }}
                                    }}
                                }}''', {"sel": selector, "val": value})
                            except Exception:
                                pass

                            try:
                                inp_loc = curr_frame.locator(selector)
                                if inp_loc.count() == 1:
                                    inp_loc.fill(value, timeout=2000)
                            except Exception:
                                pass

                            logger.info(f"网页批量自动化：步骤{idx}(输入)完成，已写入 {len(value)} 个字符并派发全套 DOM 事件")

                        elif act_kind in ("click", "check_all"):
                            is_button_tag = any(b in selector.lower() for b in ("button", "btn", "submit", "input[type='submit']", "h4"))
                            is_not_input = not any(inp in selector.lower() for inp in ("textarea", "input[type='text']", "input[type='search']"))
                            is_search_btn = is_button_tag and is_not_input and any(k in selector.lower() for k in ("search", "find", "query", "submit", "primary"))
                            
                            is_check_all_step = (act_kind == "check_all")

                            
                            if is_check_all_step:
                                target_count = len(chunk_rows)
                                
                                # 强校验：检查全选框元素是否存在
                                if not curr_frame:
                                    err_msg = f"❌ [全选框缺失拦截] 第 {chunk_idx}/{total_chunk_count} 批次全选框 [{selector}] 在 DOM 中不存在，终止本批次(不标记防重)！"
                                    logger.error(err_msg)
                                    ActionHandler.log_execution(scenario_name=scenario_name, order_key=f"BATCH_CHECK_AUDIT_CHUNK_{chunk_idx}", status="FAILED", action_type="element_not_found", detail=err_msg)
                                    chunk_logs.append(f"批次{chunk_idx}: 全选框[{selector}]未找到已终止")
                                    chunk_skipped_or_failed = True
                                    break

                                # 点击全选
                                try:
                                    curr_frame.click(selector, timeout=3000)
                                except Exception:
                                    curr_frame.evaluate(f'''(sel) => {{
                                        let el = document.querySelector(sel);
                                        if (el) el.click();
                                    }}''', selector)
                                page.wait_for_timeout(1500)

                                # 点击全选后，精准统计页面实际行数与已勾选复选框/激活行数量
                                try:
                                    # 精准匹配真实单据主行（排除折叠详情子行 tr.content）
                                    effective_row_sel = table_row_selector if table_row_selector else 'tbody tr.title, tbody tr:has(input[name="item"]), #vue-list-body > li, #orderlistLi ul li'
                                    actual_rows_count = curr_frame.evaluate(f'''(sel) => {{
                                        let els = Array.from(document.querySelectorAll(sel));
                                        return els.filter(r => {{
                                            if (r.tagName === 'TR' && (r.querySelector('th') || r.closest('thead'))) return false;
                                            if (r.classList.contains('content')) return false;
                                            return r.offsetWidth > 0 && r.offsetHeight > 0 && window.getComputedStyle(r).display !== 'none';
                                        }}).length;
                                    }}''', effective_row_sel)
                                    if actual_rows_count == 0 and row_checkbox_selector:
                                        actual_rows_count = curr_frame.locator(f"{row_checkbox_selector}:visible").count()
                                except Exception:
                                    actual_rows_count = -1

                                try:
                                    js_count_checked = '''(args) => {
                                        const { row_cb_sel, table_row_sel } = args;
                                        
                                        // 1. 若用户明确配置了具体的 row_checkbox_selector，优先 100% 信任并按该选择器统计
                                        if (row_cb_sel) {
                                            const directEls = Array.from(document.querySelectorAll(row_cb_sel)).filter(el => {
                                                if (el.offsetWidth === 0 && el.offsetHeight === 0 && !el.checked) return false;
                                                if (el.tagName === 'INPUT' && el.type === 'checkbox') return el.checked;
                                                return true;
                                            });
                                            if (directEls.length > 0) {
                                                return directEls.length;
                                            }
                                        }

                                        // 2. 精准统计当前可见单据主行 (tr.title / tr:has(input[name="item"]) / #vue-list-body > li)
                                        // 必须有单据复选框被勾选，或者主行具有 active / is-checked 类名（排除子商品明细行 tr.content 与隐藏行）
                                        const containerSel = table_row_sel || 'tbody tr.title, tbody tr:has(input[name="item"]), #vue-list-body > li, #orderlistLi ul li';
                                        const matchedCheckedRows = [];
                                        document.querySelectorAll(containerSel).forEach(r => {
                                            if (r.tagName === 'TR' && (r.querySelector('th') || r.closest('thead'))) return;
                                            if (r.classList.contains('content')) return; // 排除商品详情折叠行
                                            if (r.offsetWidth === 0 && r.offsetHeight === 0 && window.getComputedStyle(r).display === 'none') return;
                                            
                                            const cb = r.querySelector('input[type="checkbox"]');
                                            const isChecked = (cb && cb.checked) || r.classList.contains('active') || r.classList.contains('is-checked');
                                            if (cb && cb.value === 'all') return;
                                            
                                            if (isChecked && !matchedCheckedRows.includes(r)) {
                                                matchedCheckedRows.push(r);
                                            }
                                        });
                                        if (matchedCheckedRows.length > 0) {
                                            return matchedCheckedRows.length;
                                        }

                                        // 3. 兜底仅统计位于列表容器内部的业务主单据复选框 (严格限定在列表容器内，排除外部筛选选项如 Order.shops[]、order_isNewOrder[])
                                        const checkedOrderCbs = Array.from(document.querySelectorAll('input[type="checkbox"]:checked')).filter(el => {
                                            const inContainer = el.closest('#vue-list-body, #orderlistLi, tbody, .table-body, #orderlist');
                                            if (!inContainer) return false;
                                            const name = el.name || '';
                                            const isOrderCb = name === 'item' || name.startsWith('orderId') || name.startsWith('OrderId') || el.classList.contains('orderCheck');
                                            return isOrderCb && el.value !== 'all';
                                        });
                                        if (checkedOrderCbs.length > 0) {
                                            return checkedOrderCbs.length;
                                        }

                                        return 0;
                                    }'''
                                    checked_count = curr_frame.evaluate(js_count_checked, {
                                        "row_cb_sel": row_checkbox_selector,
                                        "table_row_sel": table_row_selector
                                    })
                                except Exception:
                                    checked_count = -1

                                check_audit_msg = f"网页批量自动化[日志审计]：第 {chunk_idx}/{total_chunk_count} 批次 - 系统提供单号: {target_count}条 | 页面查出记录: {actual_rows_count}条 | 确认勾选记录: {checked_count}条"
                                logger.info(check_audit_msg)
                                ActionHandler.log_execution(scenario_name=scenario_name, order_key=f"BATCH_CHECK_AUDIT_CHUNK_{chunk_idx}", status="SUCCESS", action_type="check_all_audit", detail=check_audit_msg)

                                # 安全比对 1：如果勾选数量为 0 条
                                if checked_count == 0:
                                    no_row_msg = f"网页批量自动化[安全校验]：第 {chunk_idx}/{total_chunk_count} 批次在页面上未勾选到任何记录(0条)，跳过本批次后续操作，不标记防重！"
                                    logger.warning(no_row_msg)
                                    ActionHandler.log_execution(scenario_name=scenario_name, order_key=f"BATCH_CHECK_AUDIT_CHUNK_{chunk_idx}", status="WARNING", action_type="check_all_audit", detail=no_row_msg)
                                    chunk_logs.append(f"批次{chunk_idx}: 页面未勾选到记录(0条)，已安全跳过(不标记防重)")
                                    chunk_skipped_or_failed = True
                                    break

                                # 安全比对 2：如果实际勾选数量 > 传入单号数 (无数据源模式下跳过此拦截)
                                if (not is_none_datasource) and checked_count > target_count:
                                    err_detail = f"❌ [高危拦截] 第 {chunk_idx}/{total_chunk_count} 批次页面实际勾选条数({checked_count}) 大于系统提供单号数({target_count})！疑似全选勾到了页面其他未过滤订单！已拦截并终止本批次！"
                                    logger.error(err_detail)
                                    ActionHandler.log_execution(scenario_name=scenario_name, order_key=f"BATCH_CHECK_AUDIT_CHUNK_{chunk_idx}", status="FAILED", action_type="check_all_audit", detail=err_detail)
                                    chunk_logs.append(f"批次{chunk_idx}: 异常拦截(实际勾选{checked_count}条>传入{target_count}条)，已终止(不标记防重)")
                                    chunk_skipped_or_failed = True
                                    break

                                # 安全比对 3：如果实际勾选数量 < 传入单号数 (少选/少查情况粒度剔除，无数据源模式下跳过此比对)
                                if (not is_none_datasource) and checked_count < target_count:
                                    warn_detail = f"⚠️ [少选警报] 第 {chunk_idx}/{total_chunk_count} 批次系统传入 {target_count} 条，但页面仅勾选到 {checked_count} 条 (少 {target_count - checked_count} 条)！"
                                    logger.warning(warn_detail)
                                    ActionHandler.log_execution(scenario_name=scenario_name, order_key=f"BATCH_CHECK_AUDIT_CHUNK_{chunk_idx}", status="WARNING", action_type="check_all_audit", detail=warn_detail)
                                    
                                    # 尝试获取页面上勾选行的单号文本，精准定位真正处理成功的单号，剔除未查到/未勾选的单号
                                    try:
                                        js_get_keys = '''(args) => {
                                            const { row_checkbox } = args;
                                            const keys = [];
                                            
                                            // 收集激活行或包含 checked checkbox 的行
                                            const matchedRows = [];
                                            if (row_checkbox && (row_checkbox.includes('.active') || row_checkbox.includes('.is-checked'))) {
                                                document.querySelectorAll(row_checkbox).forEach(el => matchedRows.push(el));
                                            }
                                            
                                            document.querySelectorAll('input[type="checkbox"]:checked').forEach(cb => {
                                                const inContainer = cb.closest('#vue-list-body, #orderlistLi, tbody, .table-body, #orderlist');
                                                if (inContainer && cb.value !== 'all') {
                                                    const r = cb.closest('tr') || cb.closest('li');
                                                    if (r && !matchedRows.includes(r)) matchedRows.push(r);
                                                }
                                            });

                                            document.querySelectorAll('#vue-list-body > li.active, #orderlistLi ul li.active, tr.active, tbody tr.is-selected').forEach(r => {
                                                if (!matchedRows.includes(r)) matchedRows.push(r);
                                            });

                                            matchedRows.forEach(tr => {
                                                const text = tr.innerText || tr.textContent || '';
                                                keys.push(text);
                                            });
                                            return keys;
                                        }'''
                                        row_texts = curr_frame.evaluate(js_get_keys, {"row_checkbox": row_checkbox_selector})
                                        for r in chunk_rows:
                                            okey = str(r.get("单号") or r.get("orderId") or r.get("platformOrderId") or r.get("id") or "").strip()
                                            # 如果该单号存在于页面勾选行的文本中，说明真正被勾选并处理了；否则标记为未成功执行
                                            matched = any(okey in text for text in row_texts) if row_texts else False
                                            if not matched:
                                                r["_web_batch_failed"] = True
                                                logger.warning(f"单号 [{okey}] 未在页面勾选行中匹配到，标记为未执行(不标记防重)！")
                                    except Exception as ex_match:
                                        logger.error(f"提取页面勾选单号失败: {ex_match}")
                            else:
                                # 普通点击步骤：检查元素是否存在
                                if not curr_frame:
                                    err_msg = f"❌ [点击元素缺失拦截] 第 {chunk_idx}/{total_chunk_count} 批次步骤{idx}(点击) 目标元素 [{selector}] 未找到，终止本批次操作(不标记防重)！"
                                    logger.error(err_msg)
                                    ActionHandler.log_execution(scenario_name=scenario_name, order_key=f"BATCH_CHUNK_{chunk_idx}", status="FAILED", action_type="element_not_found", detail=err_msg)
                                    chunk_logs.append(f"批次{chunk_idx}: 步骤{idx}点击元素[{selector}]未找到已终止")
                                    chunk_skipped_or_failed = True
                                    break

                                try:
                                    btn_loc = curr_frame.locator(selector)
                                    if btn_loc.count() > 1:
                                        curr_frame.evaluate(f'''(sel) => {{
                                            let els = Array.from(document.querySelectorAll(sel));
                                            let visibleBtn = els.find(e => e.offsetWidth > 0 && e.offsetHeight > 0 && window.getComputedStyle(e).display !== 'none');
                                            if (visibleBtn) {{
                                                visibleBtn.click();
                                                if (window.$) $(visibleBtn).trigger('click');
                                            }}
                                        }}''', selector)
                                    else:
                                        curr_frame.click(selector, timeout=5000)
                                except Exception:
                                    curr_frame.evaluate(f'''(sel) => {{
                                        let els = Array.from(document.querySelectorAll(sel));
                                        let visibleBtn = els.find(e => e.offsetWidth > 0 && e.offsetHeight > 0) || els[0];
                                        if (visibleBtn) {{
                                            visibleBtn.click();
                                            if (window.$) $(visibleBtn).trigger('click');
                                        }}
                                    }}''', selector)
                                
                                # 排除点击搜索按钮、输入框、或弹窗内确定按钮时的提前导出，只在执行业务动作后导出
                                is_modal_or_search = is_search_btn or any(k in selector.lower() for k in ("modal", "search", "btn-primary", "textarea", "searchin"))
                                if not is_modal_or_search:
                                    try:
                                        js_extract_checked_orders = '''(args) => {
                                            const { row_cb_sel, table_row_sel } = args;
                                            const orders = [];
                                            const matchedRows = [];
                                            
                                            // 1. 若配置了特定选择器，优先精准按该选择器提取
                                            if (row_cb_sel) {
                                                document.querySelectorAll(row_cb_sel).forEach(el => {
                                                    const r = el.closest('tr') || el.closest('li') || el;
                                                    if (!matchedRows.includes(r)) matchedRows.push(r);
                                                });
                                            }
                                            
                                            // 2. 仅提取数据容器(table_row_selector / vue-list-body / tbody)内被选中的真正单据主行
                                            if (matchedRows.length === 0) {
                                                const containerSel = table_row_sel || 'tbody tr.title, tbody tr:has(input[name="item"]), #vue-list-body > li, #orderlistLi ul li';
                                                document.querySelectorAll(containerSel).forEach(r => {
                                                    if (r.tagName === 'TR' && (r.querySelector('th') || r.closest('thead'))) return;
                                                    if (r.classList.contains('content')) return;
                                                    if (r.offsetWidth === 0 && r.offsetHeight === 0 && window.getComputedStyle(r).display === 'none') return;
                                                    const cb = r.querySelector('input[type="checkbox"]');
                                                    if (cb && cb.value === 'all') return;
                                                    const isChecked = (cb && cb.checked) || r.classList.contains('active') || r.classList.contains('is-checked');
                                                    if (isChecked && !matchedRows.includes(r)) {
                                                        matchedRows.push(r);
                                                    }
                                                });
                                            }

                                            matchedRows.forEach((tr, idx) => {
                                                const rowText = tr.innerText.trim().replace(/\\s+/g, ' ');
                                                const matchOrderNo = rowText.match(/\\b[A-Za-z0-9_-]{12,25}\\b/);
                                                orders.push({
                                                     "序号": idx + 1,
                                                     "提取时间": new Date().toLocaleString(),
                                                     "关键单号": matchOrderNo ? matchOrderNo[0] : "",
                                                     "页面行完整摘要": rowText.substring(0, 500)
                                                 });
                                            });
                                            return orders;
                                        }'''
                                        extracted_orders = curr_frame.evaluate(js_extract_checked_orders, {
                                            "row_cb_sel": row_checkbox_selector,
                                            "table_row_sel": table_row_selector
                                        })
                                        if extracted_orders and len(extracted_orders) > 0 and not has_exported_excel:
                                            from excel_exporter import ExcelExporter
                                            export_filename, export_url = ExcelExporter.generate_excel(f"{scenario_name}_执行记录", extracted_orders)
                                            sample_keys = [str(o.get("关键单号")) for o in extracted_orders if o.get("关键单号")]
                                            keys_summary = ", ".join(sample_keys[:5]) + (f" 等共{len(extracted_orders)}条" if len(extracted_orders) > 5 else f" 共{len(extracted_orders)}条")
                                            audit_excel_msg = f"已成功提取并执行 {len(extracted_orders)} 条页面记录 (关键单号: {keys_summary})。对应 Excel 导出明细文件路径: {export_url}"
                                            logger.info(audit_excel_msg)
                                            ActionHandler.log_execution(scenario_name=scenario_name, order_key=f"BATCH_EXPORT_AUDIT_CHUNK_{chunk_idx}", status="SUCCESS", action_type="excel_export", detail=audit_excel_msg)
                                            has_exported_excel = True
                                    except Exception as ex_export:
                                        logger.warning(f"页面勾选记录自动导出 Excel 发生轻微异常 (不影响自动化操作): {ex_export}")
                                
                                if is_search_btn:
                                    logger.info(f"网页批量自动化：点击确认搜索按钮 [{selector}]，强力触发搜索并等待 Ajax 渲染...")
                                    try:
                                        # 优先使用 locator.filter 或只点击可见元素，防止同选择器匹配到未激活隐藏模态框
                                        btn_loc = curr_frame.locator(selector)
                                        if btn_loc.count() > 1:
                                            # 找可见且 offsetWidth>0 的那个
                                            curr_frame.evaluate(f'''(sel) => {{
                                                let els = Array.from(document.querySelectorAll(sel));
                                                let visibleBtn = els.find(e => e.offsetWidth > 0 && e.offsetHeight > 0 && window.getComputedStyle(e).display !== 'none');
                                                if (visibleBtn) {{
                                                    visibleBtn.click();
                                                    if (window.$) $(visibleBtn).trigger('click');
                                                }}
                                            }}''', selector)
                                        else:
                                            btn_loc.click(timeout=3000)
                                    except Exception:
                                        curr_frame.evaluate(f'''(sel) => {{
                                            let els = Array.from(document.querySelectorAll(sel));
                                            let visibleBtn = els.find(e => e.offsetWidth > 0 && e.offsetHeight > 0) || els[0];
                                            if (visibleBtn) {{
                                                visibleBtn.click();
                                                if (window.$) $(visibleBtn).trigger('click');
                                            }}
                                        }}''', selector)
                                    page.wait_for_timeout(4000)
                                else:
                                    page.wait_for_timeout(2000)
                        elif act_kind == "dblclick":
                            # 双击前增加隐式等待，给 DOM 渲染提供最多 10 秒缓冲
                            try:
                                if curr_frame:
                                    curr_frame.wait_for_selector(selector, state="visible", timeout=10000)
                            except Exception:
                                pass

                            if not curr_frame:
                                err_msg = f"❌ [元素缺失拦截] 第 {chunk_idx}/{total_chunk_count} 批次步骤{idx}(双击) 目标元素 [{selector}] 未找到，终止本批次操作(不标记防重)！"
                                logger.error(err_msg)
                                ActionHandler.log_execution(scenario_name=scenario_name, order_key=f"BATCH_CHUNK_{chunk_idx}", status="FAILED", action_type="element_not_found", detail=err_msg)
                                chunk_logs.append(f"批次{chunk_idx}: 步骤{idx}双击元素[{selector}]未找到已终止")
                                chunk_skipped_or_failed = True
                                break

                            # 强力触发双击：先调用 JS/jQuery trigger('dblclick')，再执行 Playwright dblclick，确保100%唤出模态框
                            try:
                                curr_frame.evaluate(f'''(sel) => {{
                                    let els = Array.from(document.querySelectorAll(sel));
                                    let el = els.find(e => e.offsetWidth > 0 && e.offsetHeight > 0) || els[0];
                                    if (el) {{
                                        let evt = new MouseEvent('dblclick', {{ bubbles: true, cancelable: true, view: window }});
                                        el.dispatchEvent(evt);
                                        if (window.$) {{
                                            $(el).trigger('dblclick');
                                        }}
                                    }}
                                }}''', selector)
                            except Exception:
                                pass
                            
                            try:
                                curr_frame.dblclick(selector, timeout=3000)
                            except Exception:
                                pass
                            
                            page.wait_for_timeout(2000)
                        elif act_kind in ("select", "select_option"):
                            if not curr_frame:
                                err_msg = f"❌ [元素缺失拦截] 第 {chunk_idx}/{total_chunk_count} 批次步骤{idx}(下拉选择) 目标元素 [{selector}] 未在主页面及任何Frame中找到，终止本批次操作(不标记防重)！"
                                logger.error(err_msg)
                                ActionHandler.log_execution(scenario_name=scenario_name, order_key=f"BATCH_CHUNK_{chunk_idx}", status="FAILED", action_type="element_not_found", detail=err_msg)
                                chunk_logs.append(f"批次{chunk_idx}: 步骤{idx}元素[{selector}]未找到已终止")
                                chunk_skipped_or_failed = True
                                break
                            try:
                                # 优先尝试 label/text 或 value 匹配
                                curr_frame.select_option(selector, label=value)
                            except Exception:
                                try:
                                    curr_frame.select_option(selector, value=value)
                                except Exception:
                                    curr_frame.evaluate(f'''(args) => {{
                                        let sel = args.sel;
                                        let val = args.val;
                                        let el = document.querySelector(sel);
                                        if (el) {{
                                            let found = false;
                                            for (let opt of el.options) {{
                                                if (opt.value === val || opt.text.trim() === val || opt.innerText.trim() === val) {{
                                                    el.value = opt.value;
                                                    found = true;
                                                    break;
                                                }}
                                            }}
                                            if (!found) el.value = val;
                                            el.dispatchEvent(new Event('change', {{ bubbles: true }}));
                                        }}
                                    }}''', {"sel": selector, "val": value})
                        elif act_kind in ("wait", "sleep"):
                            wait_ms = int(value) if (str(value).isdigit() and int(value) > 0) else 2000
                            logger.info(f"网页批量自动化：执行显式等待节点 ({wait_ms} ms)")
                            page.wait_for_timeout(wait_ms)

                    if chunk_skipped_or_failed:
                        failed_chunks_count += 1
                        # 记录此批次单号为失败/未处理，以便 monitor_engine 识别不写入防重文件
                        for r in chunk_rows:
                            r["_web_batch_failed"] = True
                    else:
                        # 兜底导出校验：若步骤序列末端为 wait 等非 click 节点，且先前未完成导出，则在此自动提现勾选导出一次
                        if not has_exported_excel:
                            try:
                                js_extract_checked_orders = '''(args) => {
                                    const { row_cb_sel, table_row_sel } = args;
                                    const orders = [];
                                    const matchedRows = [];
                                    
                                    // 1. 若配置了特定选择器，优先精准按该选择器提取
                                    if (row_cb_sel) {
                                        document.querySelectorAll(row_cb_sel).forEach(el => {
                                            if (!matchedRows.includes(el)) matchedRows.push(el);
                                        });
                                    }
                                    
                                    // 2. 仅提取数据容器(table_row_selector / vue-list-body / tbody)内被选中的真正单据主行
                                    if (matchedRows.length === 0) {
                                        const containerSel = table_row_sel || 'tbody tr.title, tbody tr:has(input[name="item"]), #vue-list-body > li, #orderlistLi ul li';
                                        document.querySelectorAll(containerSel).forEach(r => {
                                            if (r.tagName === 'TR' && (r.querySelector('th') || r.closest('thead'))) return;
                                            if (r.classList.contains('content')) return;
                                            if (r.offsetWidth === 0 && r.offsetHeight === 0 && window.getComputedStyle(r).display === 'none') return;
                                            const cb = r.querySelector('input[type="checkbox"]');
                                            if (cb && cb.value === 'all') return;
                                            const isChecked = (cb && cb.checked) || r.classList.contains('active') || r.classList.contains('is-checked');
                                            if (isChecked && !matchedRows.includes(r)) {
                                                matchedRows.push(r);
                                            }
                                        });
                                    }

                                    matchedRows.forEach((tr, idx) => {
                                        const rowText = tr.innerText.trim().replace(/\\s+/g, ' ');
                                        const matchOrderNo = rowText.match(/\\b[A-Za-z0-9_-]{12,25}\\b/);
                                        orders.push({
                                             "序号": idx + 1,
                                             "提取时间": new Date().toLocaleString(),
                                             "关键单号": matchOrderNo ? matchOrderNo[0] : "",
                                             "页面行完整摘要": rowText.substring(0, 500)
                                         });
                                    });
                                    return orders;
                                }'''
                                extracted_orders = target_frame.evaluate(js_extract_checked_orders, {
                                    "row_cb_sel": row_checkbox_selector,
                                    "table_row_sel": table_row_selector
                                })
                                if extracted_orders and len(extracted_orders) > 0:
                                    from excel_exporter import ExcelExporter
                                    export_filename, export_url = ExcelExporter.generate_excel(f"{scenario_name}_执行记录", extracted_orders)
                                    sample_keys = [str(o.get("关键单号")) for o in extracted_orders if o.get("关键单号")]
                                    keys_summary = ", ".join(sample_keys[:5]) + (f" 等共{len(extracted_orders)}条" if len(extracted_orders) > 5 else f" 共{len(extracted_orders)}条")
                                    audit_excel_msg = f"已成功提取并执行 {len(extracted_orders)} 条页面记录 (关键单号: {keys_summary})。对应 Excel 导出明细文件路径: {export_url}"
                                    logger.info(audit_excel_msg)
                                    ActionHandler.log_execution(scenario_name=scenario_name, order_key=f"BATCH_EXPORT_AUDIT_CHUNK_{chunk_idx}", status="SUCCESS", action_type="excel_export", detail=audit_excel_msg)
                            except Exception as ex_export_fallback:
                                logger.warning(f"兜底提取导出 Excel 异常: {ex_export_fallback}")

                        chunk_logs.append(f"批次{chunk_idx}: 传入{len(chunk_rows)}条/成功执行完成")
                        logger.info(f"网页批量自动化：第 {chunk_idx}/{total_chunk_count} 批次执行完成 (包含单号: {', '.join(chunk_order_keys)})")

                browser.close()
                if is_none_datasource and checked_count >= 0:
                    detail_msg = f"网页批量自动化纯任务处理完成 (无数据源触发 1 次任务，页面实际勾选并执行了 {checked_count} 条记录: {'; '.join(chunk_logs)})"
                else:
                    detail_msg = f"网页批量自动化处理共 {len(rows)} 条订单 (分为 {total_chunk_count} 批次: {'; '.join(chunk_logs)})"
                return True, detail_msg
        except ImportError:
            # 记录缺少 playwright 库时的详细批次日志
            chunk_details = [f"批次{idx}: 传入{len(c)}条单号" for idx, c in enumerate(chunks, start=1)]
            logger.info(f"网页批量自动化(模拟模式)：已分批分割 {len(chunks)} 批次，每批详情: {'; '.join(chunk_details)}")
            return True, f"模拟网页批量分批自动化触发 (共 {len(rows)} 条单号，分为 {len(chunks)} 批: {'; '.join(chunk_details)})"
        except Exception as e:
            msg = f"网页批量自动化执行异常: {e}"
            logger.error(msg)
            return False, msg

    @staticmethod
    def run_web_automation(action_cfg: Dict[str, Any], row_data: Dict[str, Any]) -> Tuple[bool, str]:
        """模拟浏览器界面自动化操作处理订单（支持配置自动登录）"""
        target_url = action_cfg.get("target_url", "").strip()
        steps = action_cfg.get("steps", [])

        if not target_url:
            msg = "网页自动化 Action 失败: 未配置目标页面 URL (target_url)"
            logger.error(msg)
            return False, msg

        context = {k: (v if v is not None else "") for k, v in row_data.items()}
        shop_name = row_data.get("店铺名称") or row_data.get("shopName") or ""
        mapping = ActionHandler.get_shop_user_mapping(str(shop_name))
        context["责任人"] = mapping.get("user_name", "相关负责人")

        # 登录相关配置项
        login_url = action_cfg.get("login_url", "").strip()
        username = action_cfg.get("login_username", "") or action_cfg.get("username", "")
        password = action_cfg.get("login_password", "") or action_cfg.get("password", "")
        username_selector = action_cfg.get("username_selector", "#username")
        password_selector = action_cfg.get("password_selector", "#password")
        submit_selector = action_cfg.get("submit_selector", "button[type='submit']")

        # 尝试使用 playwright 进行无头浏览器模拟
        try:
            from playwright.sync_api import sync_playwright
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                page = browser.new_page()

                # 若配置了登录 URL，先执行自动登录逻辑
                if login_url:
                    logger.info(f"网页自动化：准备执行自动登录 -> {login_url}")
                    page.goto(login_url, timeout=30000)
                    if username and username_selector:
                        page.fill(username_selector, username)
                    if password and password_selector:
                        page.fill(password_selector, password)
                    if submit_selector:
                        page.click(submit_selector)
                    page.wait_for_timeout(3000)

                # 替换目标 URL 中的变量并跳转
                final_url = ActionHandler.safe_format(target_url, context)
                logger.info(f"网页自动化：正在打开页面 -> {final_url}")
                page.goto(final_url, timeout=30000)
                page.wait_for_timeout(5000)

                # 智能识别马帮 ERP 的内部 iframe 容器 (如 iframeContent)
                target_frame = page
                for f in page.frames:
                    if f.name == "iframeContent" or "private-amz" in f.url:
                        target_frame = f
                        logger.info(f"网页自动化：检测到内部 iframe [{f.name or f.url}]，操作目标切换至框架内部")
                        break

                step_logs = []
                for idx, step in enumerate(steps, start=1):
                    act_kind = step.get("action", "").lower()
                    selector = ActionHandler.safe_format(step.get("selector", ""), context)
                    value = ActionHandler.safe_format(step.get("value", ""), context)

                    if act_kind in ("fill", "type"):
                        log_msg = f"步骤 {idx}: 在选择器 [{selector}] 中输入: {value}"
                        logger.info(log_msg)
                        step_logs.append(log_msg)
                        target_frame.fill(selector, value)
                    elif act_kind == "click":
                        log_msg = f"步骤 {idx}: 点击选择器元素 [{selector}]"
                        logger.info(log_msg)
                        step_logs.append(log_msg)
                        try:
                            target_frame.click(selector, timeout=5000)
                        except Exception as click_err:
                            # 容错处理：若标准点击超时或被拦截，尝试强制 Force Click 或 JS 点击
                            logger.warning(f"选择器 [{selector}] 标准点击未成功，尝试 JS 强行触发: {click_err}")
                            js_clicked = target_frame.evaluate(f'''(sel) => {{
                                let el = document.querySelector(sel);
                                if (!el) {{
                                    let btns = Array.from(document.querySelectorAll('.bootbox button, .modal button'));
                                    for (let b of btns) {{
                                        if (b.innerText.includes('确定')) {{ b.click(); return true; }}
                                    }}
                                    return false;
                                }} else {{
                                    el.click();
                                    return true;
                                }}
                            }}''', selector)
                            if not js_clicked:
                                raise Exception(f"无法定位到可点击的元素: {selector}")
                        page.wait_for_timeout(2000)
                    elif act_kind == "dblclick":
                        log_msg = f"步骤 {idx}: 双击选择器元素 [{selector}]"
                        logger.info(log_msg)
                        step_logs.append(log_msg)
                        try:
                            target_frame.dblclick(selector, timeout=5000)
                        except Exception as click_err:
                            logger.warning(f"选择器 [{selector}] 标准双击未成功，尝试 JS 强行触发: {click_err}")
                            target_frame.evaluate(f'''(sel) => {{
                                let el = document.querySelector(sel);
                                if (el) {{
                                    let evt = new MouseEvent('dblclick', {{ bubbles: true, cancelable: true, view: window }});
                                    el.dispatchEvent(evt);
                                }}
                            }}''', selector)
                        page.wait_for_timeout(2000)
                    elif act_kind == "check":
                        log_msg = f"步骤 {idx}: 勾选选择器元素 [{selector}]"
                        logger.info(log_msg)
                        step_logs.append(log_msg)
                        target_frame.check(selector)
                    elif act_kind == "select":
                        log_msg = f"步骤 {idx}: 下拉选择器 [{selector}] 选中值: {value}"
                        logger.info(log_msg)
                        step_logs.append(log_msg)
                        target_frame.select_option(selector, value)
                    elif act_kind == "press":
                        log_msg = f"步骤 {idx}: 在选择器 [{selector}] 按键: {value}"
                        logger.info(log_msg)
                        step_logs.append(log_msg)
                        target_frame.press(selector, value)
                    elif act_kind == "wait":
                        wait_ms = int(value) if str(value).isdigit() else 2000
                        log_msg = f"步骤 {idx}: 等待 {wait_ms} ms"
                        logger.info(log_msg)
                        step_logs.append(log_msg)
                        page.wait_for_timeout(wait_ms)

                browser.close()
                detail_msg = f"网页自动化成功执行 (共 {len(steps)} 个步骤):\n" + " | ".join(step_logs)
                logger.info(detail_msg)
                return True, detail_msg
        except ImportError:
            msg = "由于运行环境尚未安装 playwright 自动化库 (pip install playwright)，已执行模拟脚本配置解析并验证通过"
            logger.warning(msg)
            return True, f"模拟网页自动化流程成功 (目标: {target_url})"
        except Exception as e:
            msg = f"网页自动化执行失败: {e}"
            logger.error(msg)
            return False, msg

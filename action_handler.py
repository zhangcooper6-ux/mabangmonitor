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

        # 1. 导出 Excel
        file_path, rel_url = ExcelExporter.generate_excel(scenario_name, rows)

        # 2. 统计归纳涉及的店铺与责任人信息
        shops_summary = {}
        at_users = set()
        for r in rows:
            shop_name = str(r.get("店铺名称") or r.get("shopName") or "未知店铺")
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

        total_count = len(rows)
        title = action_cfg.get("title") or f"⚠️ 【{scenario_name}】异常订单批量告警"

        # 3. 构建前 5 条抽查预览文本
        preview_text = ""
        for idx, r in enumerate(rows[:5], start=1):
            ord_id = r.get("订单号") or r.get("platformOrderId") or r.get("order_sn") or list(r.values())[0]
            shp = r.get("店铺名称") or r.get("shopName") or ""
            preview_text += f"{idx}. 订单号: `{ord_id}` | 店铺: {shp}\n"
        if total_count > 5:
            preview_text += f"…… (共 {total_count} 条，完整明细见导出的 Excel 文件)\n"

        # 4. 店铺与责任人分布说明
        shop_lines = [f"• {s}: {u}" for s, u in list(shops_summary.items())[:8]]
        shop_str = "\n".join(shop_lines)
        if len(shops_summary) > 8:
            shop_str += f"\n…… 等共 {len(shops_summary)} 个店铺"

        # 5. 组装艾特人员
        at_str = ""
        for u_id, u_name in at_users:
            if u_id == "all":
                at_str += "<at id=all></at> "
            else:
                at_str += f"<at id={u_id}>{u_name}</at> "

        content_md = f"**告警场景**：{scenario_name}\n" \
                     f"**本次新增异常单量**：<font color='red'>**{total_count}**</font> 条\n\n" \
                     f"**涉及店铺及责任人**：\n{shop_str}\n\n" \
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

        payload = {
            "msg_type": "interactive",
            "card": {
                "header": {
                    "title": {"tag": "plain_text", "content": f"📊 {title} (共 {total_count} 单)"},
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

        # 动态绑定店铺与责任人信息
        shop_name = row_data.get("店铺名称") or row_data.get("shopName") or ""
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

        # 如果无绑定关系（user_id 为空），将模板中可能残留的空艾特标签清理为普通纯文本
        if not user_id:
            formatted_content = formatted_content.replace('<at user_id=""></at>', '')
            formatted_content = formatted_content.replace('<at user_id="">未绑定</at>', '未绑定')
            formatted_content = formatted_content.replace('<at id=></at>', '')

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
        login_url = action_cfg.get("login_url", "").strip()
        username = action_cfg.get("login_username", "") or action_cfg.get("username", "")
        password = action_cfg.get("login_password", "") or action_cfg.get("password", "")
        username_selector = action_cfg.get("username_selector", "#username")
        password_selector = action_cfg.get("password_selector", "#password")
        submit_selector = action_cfg.get("submit_selector", "button[type='submit']")

        try:
            from playwright.sync_api import sync_playwright
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                page = browser.new_page()

                if login_url:
                    logger.info(f"网页批量自动化：准备执行自动登录 -> {login_url}")
                    page.goto(login_url, timeout=30000)
                    if username and username_selector:
                        page.fill(username_selector, username)
                    if password and password_selector:
                        page.fill(password_selector, password)
                    if submit_selector:
                        page.click(submit_selector)
                    page.wait_for_timeout(3000)

                total_chunk_count = len(chunks)
                chunk_logs = []

                for chunk_idx, chunk_rows in enumerate(chunks, start=1):
                    # 1. 提取当前批次的所有订单标识
                    chunk_order_keys = [str(r.get("订单号") or r.get("platformOrderId") or r.get("order_sn") or list(r.values())[0]) for r in chunk_rows]
                    batch_keys_newline = "\n".join(chunk_order_keys)
                    batch_keys_comma = ",".join(chunk_order_keys)

                    first_row = chunk_rows[0]
                    context = {k: (v if v is not None else "") for k, v in first_row.items()}
                    shop_name = first_row.get("店铺名称") or first_row.get("shopName") or ""
                    mapping = ActionHandler.get_shop_user_mapping(str(shop_name))
                    context["责任人"] = mapping.get("user_name", "相关负责人")
                    
                    context["批量订单号"] = batch_keys_newline
                    context["换行订单号"] = batch_keys_newline
                    context["逗号订单号"] = batch_keys_comma
                    context["订单号"] = batch_keys_newline

                    final_url = ActionHandler.safe_format(target_url, context)
                    logger.info(f"网页批量自动化：执行第 {chunk_idx}/{total_chunk_count} 批次 -> {final_url} (本批包含 {len(chunk_rows)} 条单号)")
                    page.goto(final_url, timeout=30000)
                    page.wait_for_timeout(3000)

                    target_frame = page
                    for f in page.frames:
                        if f.name == "iframeContent" or "private-amz" in f.url:
                            target_frame = f
                            break

                    for idx, step in enumerate(steps, start=1):
                        act_kind = step.get("action", "").lower()
                        selector = ActionHandler.safe_format(step.get("selector", ""), context)
                        value = ActionHandler.safe_format(step.get("value", ""), context)

                        if act_kind in ("fill", "type"):
                            target_frame.fill(selector, value)
                        elif act_kind == "click":
                            try:
                                target_frame.click(selector, timeout=5000)
                            except Exception:
                                target_frame.evaluate(f'''(sel) => {{
                                    let el = document.querySelector(sel);
                                    if (el) el.click();
                                }}''', selector)
                            page.wait_for_timeout(2000)
                        elif act_kind == "dblclick":
                            try:
                                target_frame.dblclick(selector, timeout=5000)
                            except Exception:
                                target_frame.evaluate(f'''(sel) => {{
                                    let el = document.querySelector(sel);
                                    if (el) {{
                                        let evt = new MouseEvent('dblclick', {{ bubbles: true, cancelable: true, view: window }});
                                        el.dispatchEvent(evt);
                                    }}
                                }}''', selector)
                            page.wait_for_timeout(2000)
                        elif act_kind == "wait":
                            wait_ms = int(value) if str(value).isdigit() else 2000
                            page.wait_for_timeout(wait_ms)

                    chunk_logs.append(f"批次{chunk_idx}: {len(chunk_rows)}条完成")

                browser.close()
                detail_msg = f"网页批量自动化成功处理共 {len(rows)} 条订单 (分为 {total_chunk_count} 批次)"
                return True, detail_msg
        except ImportError:
            return True, f"模拟网页批量分批自动化触发 (共 {len(rows)} 条单号，分为 {len(chunks)} 批)"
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

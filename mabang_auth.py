import time
import json
import hmac
import hashlib
import requests
from typing import Dict, Any, Tuple, Union, Optional

def fetch_mabang_api(
    url: str,
    appkey: str,
    secret: str,
    api_name: str,
    version: str = "1",
    data: Union[Dict[str, Any], str] = None,
    method: str = "POST",
    headers: Dict[str, str] = None,
    timeout: int = 30
) -> Tuple[bool, Any, str]:
    """
    马帮 OpenAPI v2 鉴权请求封装
    :param url: 接口地址，默认为 https://gwapi.mabangerp.com/api/v2
    :param appkey: 马帮 AppKey
    :param secret: 马帮 Secret Key
    :param api_name: 调用的 API 名称 (如 order.get-order-list)
    :param version: 接口版本，默认 '1'
    :param data: 业务请求参数 (dict 或 JSON 字符串)
    :param method: 请求方式 (POST/GET)
    :param headers: 自定义 Header
    :param timeout: 超时时间
    :return: (is_success, response_data_or_json, message_str)
    """
    if not url or not url.strip():
        url = "https://gwapi.mabangerp.com/api/v2"
    else:
        url = url.strip()

    if isinstance(data, str) and data.strip():
        try:
            data_obj = json.loads(data.strip())
        except Exception:
            data_obj = {}
    elif isinstance(data, dict):
        data_obj = data
    else:
        data_obj = {}

    timestamp = str(int(time.time()))
    payload_dict = {
        "api": api_name.strip(),
        "appkey": appkey.strip(),
        "data": data_obj,
        "timestamp": timestamp,
        "version": str(version).strip() if version else "1"
    }

    json_body_str = json.dumps(payload_dict, ensure_ascii=False, separators=(',', ':'))

    signature = hmac.new(
        secret.strip().encode('utf-8'),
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
        if method.upper() == "GET":
            resp = requests.get(url, params={"body": json_body_str}, headers=req_headers, timeout=timeout)
        else:
            resp = requests.post(url, data=json_body_str.encode('utf-8'), headers=req_headers, timeout=timeout)

        if 200 <= resp.status_code < 300:
            try:
                res_json = resp.json()
                return True, res_json, "请求成功"
            except Exception:
                return True, resp.text, "请求成功（非标准 JSON）"
        else:
            return False, None, f"HTTP 请求失败 [{resp.status_code}]: {resp.text[:200]}"
    except Exception as e:
        return False, None, f"网络请求异常: {str(e)}"

def fetch_mabang_api_paginated(
    url: str,
    appkey: str,
    secret: str,
    api_name: str,
    version: str = "1",
    data: Union[Dict[str, Any], str] = None,
    method: str = "POST",
    headers: Dict[str, str] = None,
    page_size: Optional[int] = None,
    max_pages: Optional[int] = 1,
    data_path: str = "",
    timeout: int = 30
) -> Tuple[bool, Any, str, list]:
    """
    马帮 OpenAPI v2 带分页 (maxRows + cursor / nextCursor) 请求封装
    :return: (is_success, last_res_json, message, all_extracted_rows)
    """
    if isinstance(data, str) and data.strip():
        try:
            data_obj = json.loads(data.strip())
        except Exception:
            data_obj = {}
    elif isinstance(data, dict):
        data_obj = dict(data)
    else:
        data_obj = {}

    # 1. 确定 maxRows (每页条数)
    # 马帮 maxRows 优先看参数是否有传，未赋值则再用界面配置的 page_size，若都没有则默认 100，上限支持 1000
    param_max_rows = data_obj.get("maxRows")
    if param_max_rows is not None and str(param_max_rows).strip() != "":
        try:
            max_rows = int(param_max_rows)
        except Exception:
            max_rows = 100
    elif page_size is not None and str(page_size).isdigit() and int(page_size) > 0:
        max_rows = int(page_size)
    else:
        max_rows = 100

    # 强制限制 1 ~ 1000
    max_rows = max(1, min(1000, max_rows))
    data_obj["maxRows"] = max_rows

    # 2. 翻页页数上限
    try:
        max_p = max(1, int(max_pages or 1))
    except Exception:
        max_p = 1

    all_rows = []
    last_res_json = None
    current_page = 1
    current_cursor = data_obj.get("cursor", None)

    while current_page <= max_p:
        if current_cursor is not None and str(current_cursor).strip() != "":
            data_obj["cursor"] = str(current_cursor).strip()

        success, res_json, msg = fetch_mabang_api(
            url=url,
            appkey=appkey,
            secret=secret,
            api_name=api_name,
            version=version,
            data=data_obj,
            method=method,
            headers=headers,
            timeout=timeout
        )
        if not success:
            if current_page == 1:
                return False, res_json, msg, []
            else:
                break

        last_res_json = res_json

        # 判断马帮业务错误码 (支持 0, 200, "0", "200", "success")
        code_val = str(res_json.get("code", "")).strip().lower() if isinstance(res_json, dict) and "code" in res_json else "0"
        if code_val not in ("0", "200", "success"):
            if current_page == 1:
                err_msg = res_json.get("message") or f"错误码 code={res_json.get('code')}"
                return False, res_json, f"马帮接口返回失败: {err_msg}", []
            else:
                break

        # 提取数据列表节点
        extracted = res_json
        if data_path and data_path.strip():
            for p in data_path.strip().split("."):
                if isinstance(extracted, dict) and p in extracted:
                    extracted = extracted[p]
                elif isinstance(extracted, list) and p.isdigit():
                    idx = int(p)
                    if 0 <= idx < len(extracted):
                        extracted = extracted[idx]
        elif isinstance(res_json, dict) and "data" in res_json and isinstance(res_json["data"], dict):
            if "data" in res_json["data"]:
                extracted = res_json["data"]["data"]
            elif "list" in res_json["data"]:
                extracted = res_json["data"]["list"]
            elif "rows" in res_json["data"]:
                extracted = res_json["data"]["rows"]

        if isinstance(extracted, dict):
            page_rows = [extracted]
        elif isinstance(extracted, list):
            page_rows = []
            for item in extracted:
                if isinstance(item, dict):
                    # 如果元素中包含 warehouseList 或 warehouse 或 warehouse_list 嵌套列表，按 [仓库 + SKU] 进行展开扁平化处理
                    wh_list = item.get("warehouseList") or item.get("warehouse") or item.get("warehouse_list") or item.get("warehouses")
                    if isinstance(wh_list, list) and len(wh_list) > 0:
                        stock_sku = item.get("stockSku") or item.get("stock_sku") or item.get("sku") or ""
                        grid_code = item.get("gridCode") or item.get("grid_code") or ""
                        for wh in wh_list:
                            if isinstance(wh, dict):
                                flat_item = dict(item)
                                # 移除列表字段，防止嵌套列表污染
                                flat_item.pop("warehouseList", None)
                                flat_item.pop("warehouse", None)
                                flat_item.pop("warehouse_list", None)
                                flat_item.pop("warehouses", None)
                                # 填充/覆盖仓库层级字段
                                flat_item.update(wh)
                                flat_item["stockSku"] = stock_sku
                                flat_item["gridCode"] = wh.get("gridCode") or grid_code
                                # 构造组合告警唯一 Key (例如 1098383-3000446)
                                wh_id = wh.get("warehouseId") or wh.get("warehouse_id") or ""
                                flat_item["stock_key"] = f"{wh_id}-{stock_sku}" if wh_id and stock_sku else stock_sku
                                page_rows.append(flat_item)
                    else:
                        page_rows.append(item)
        else:
            page_rows = [{"val": str(extracted)}]

        if page_rows:
            all_rows.extend(page_rows)

        # 查找下一页游标 nextCursor
        next_cursor = None
        if isinstance(res_json, dict):
            data_field = res_json.get("data")
            if isinstance(data_field, dict):
                next_cursor = data_field.get("nextCursor") or data_field.get("next_cursor") or data_field.get("cursor")
            if not next_cursor:
                next_cursor = res_json.get("nextCursor") or res_json.get("next_cursor")

        # 判断终止条件
        if not page_rows or not next_cursor or str(next_cursor).strip() == "" or str(next_cursor).strip() == str(current_cursor or "").strip():
            break

        current_cursor = str(next_cursor).strip()
        current_page += 1

    return True, last_res_json, "请求成功", all_rows

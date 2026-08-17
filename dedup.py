import json
import os
import time
import datetime
import logging
from typing import Set

logger = logging.getLogger("OrderMonitor.Dedup")

class DedupManager:
    """订单处理状态去重管理器，防止重复对同一个订单执行操作"""
    def __init__(self, storage_file: str = "processed_orders.json"):
        self.storage_file = storage_file
        self.processed_keys: Set[str] = set()
        self._load()

    def _load(self):
        if os.path.exists(self.storage_file):
            try:
                with open(self.storage_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    self.processed_records = {}
                    for k, v in data.items():
                        if isinstance(v, dict):
                            self.processed_records[k] = v
                        else:
                            self.processed_records[k] = {"timestamp": v}
                    self.processed_keys = set(self.processed_records.keys())
                logger.info(f"成功加载防重数据，已有记录: {len(self.processed_keys)} 条")
            except Exception as e:
                logger.error(f"加载防重文件失败: {e}")
                self.processed_keys = set()
                self.processed_records = {}
        else:
            self.processed_keys = set()
            self.processed_records = {}

    def _save(self):
        try:
            with open(self.storage_file, "w", encoding="utf-8") as f:
                json.dump(self.processed_records, f, ensure_ascii=False, indent=2)
        except Exception as e:
            logger.error(f"保存防重文件失败: {e}")

    def is_processed(self, scenario_name: str, order_key: str) -> bool:
        """根据场景名称和订单标识判断是否已处理过"""
        unique_id = f"{scenario_name}:{order_key}"
        return unique_id in self.processed_keys

    def mark_processed(self, scenario_name: str, order_key: str, shop_name: str = "", user_name: str = "", created_at: str = ""):
        """标记该场景下的订单已被处理，可附带店铺名称、责任人与创建时间(仅做参考)"""
        unique_id = f"{scenario_name}:{order_key}"
        self.processed_keys.add(unique_id)
        now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.processed_records[unique_id] = {
            "timestamp": time.time(),
            "record_time": now_str,
            "created_at": created_at or "-",
            "shop_name": shop_name or "",
            "user_name": user_name or ""
        }
        self._save()

    def remove_record(self, scenario_name: str, order_key: str) -> bool:
        """指定场景和单号精准删除一条防重记录"""
        unique_id = f"{scenario_name}:{order_key}"
        if unique_id in self.processed_keys:
            self.processed_keys.remove(unique_id)
            if unique_id in self.processed_records:
                del self.processed_records[unique_id]
            self._save()
            return True
        return False

    def clear_all(self):
        """清空所有防重记录"""
        self.processed_keys.clear()
        self.processed_records.clear()
        self._save()

    def remove_scenario_records(self, scenario_name: str) -> int:
        """清空指定场景下的所有防重记录"""
        to_remove = [k for k in self.processed_keys if k.startswith(f"{scenario_name}:")]
        for k in to_remove:
            self.processed_keys.remove(k)
            if k in self.processed_records:
                del self.processed_records[k]
        if to_remove:
            self._save()
        return len(to_remove)

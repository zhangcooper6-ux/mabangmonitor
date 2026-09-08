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

    def archive_and_clean_older_than(self, days: int = 60, scenario_name: str = "") -> dict:
        """
        清理并归档超过指定天数的防重记录到 SQLite archived_dedup_records 表中
        """
        from app_db import get_db
        import datetime

        now_ts = time.time()
        cutoff_ts = now_ts - (days * 86400)
        cutoff_dt_str = (datetime.datetime.now() - datetime.timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")

        conn = get_db()
        cursor = conn.cursor()

        # 查找店铺映射
        cursor.execute("SELECT shop_name, user_name FROM shop_user_mappings")
        shop_map = {row["shop_name"]: row["user_name"] for row in cursor.fetchall()}

        keys_to_archive = []
        archive_rows = []

        for unique_id, info in list(self.processed_records.items()):
            if ":" in unique_id:
                parts = unique_id.split(":", 1)
                s_name, o_key = parts[0], parts[1]
            else:
                s_name, o_key = "未知场景", unique_id

            if scenario_name and s_name != scenario_name:
                continue

            rec_ts = None
            if isinstance(info, dict):
                rec_ts = info.get("timestamp")
                if not rec_ts and info.get("record_time"):
                    try:
                        dt = datetime.datetime.strptime(info["record_time"], "%Y-%m-%d %H:%M:%S")
                        rec_ts = dt.timestamp()
                    except Exception:
                        pass
            elif isinstance(info, (int, float)):
                rec_ts = float(info)

            # 如果没有时间戳信息，默认不按超时清理，或者若创建时间有效则比对
            if rec_ts is None:
                continue

            if rec_ts < cutoff_ts:
                shop_name = info.get("shop_name", "") if isinstance(info, dict) else ""
                user_name = info.get("user_name", "") if isinstance(info, dict) else ""
                if shop_name and not user_name:
                    user_name = shop_map.get(shop_name, "未绑定")
                order_created_at = info.get("created_at", "") if isinstance(info, dict) else ""
                record_time = info.get("record_time", "") if isinstance(info, dict) else ""
                if not record_time and rec_ts:
                    record_time = datetime.datetime.fromtimestamp(rec_ts).strftime("%Y-%m-%d %H:%M:%S")

                keys_to_archive.append(unique_id)
                archive_rows.append((s_name, o_key, shop_name or "-", user_name or "-", order_created_at or "-", record_time or "-"))

        if archive_rows:
            cursor.executemany("""
            INSERT INTO archived_dedup_records (scenario_name, order_key, shop_name, user_name, order_created_at, record_time)
            VALUES (?, ?, ?, ?, ?, ?)
            """, archive_rows)
            conn.commit()

        conn.close()

        # 从内存和活跃 JSON 中移除
        for k in keys_to_archive:
            if k in self.processed_keys:
                self.processed_keys.remove(k)
            if k in self.processed_records:
                del self.processed_records[k]

        if keys_to_archive:
            self._save()

        logger.info(f"防重记录清理归档完成: 成功归档并清理 {len(keys_to_archive)} 条 (超过 {days} 天, 截止时间: {cutoff_dt_str})")
        return {
            "archived_count": len(keys_to_archive),
            "cutoff_time": cutoff_dt_str,
            "days": days,
            "scenario_name": scenario_name or "全部场景"
        }

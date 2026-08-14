import time
import json
import logging
from typing import Dict, Any, List

from db_manager import DBManager
from dedup import DedupManager
from action_handler import ActionHandler
from app_db import get_db

logger = logging.getLogger("OrderMonitor.Engine")

class OrderMonitorEngine:
    def __init__(self):
        self.dedup_manager = DedupManager("processed_orders.json")

    def run_scenario(self, scenario: Dict[str, Any]) -> Dict[str, Any]:
        name = scenario.get("name")
        enabled = scenario.get("enabled", 1)
        if not enabled:
            logger.info(f"场景 [{name}] 未启用，跳过执行。")
            return {"scenario": name, "total": 0, "processed": 0, "status": "SKIPPED"}

        sql = scenario.get("sql_text") or scenario.get("sql")
        actions_json = scenario.get("actions_json")
        if isinstance(actions_json, str):
            actions = json.loads(actions_json)
        else:
            actions = scenario.get("actions", [])

        order_key_field = scenario.get("order_key_field", "订单号")

        logger.info(f"开始扫描场景: [{name}]")
        try:
            rows = DBManager.fetch_all(sql)
        except Exception as e:
            logger.error(f"场景 [{name}] 执行 SQL 查询报错: {e}")
            return {"scenario": name, "total": 0, "processed": 0, "status": "ERROR", "message": str(e)}

        logger.info(f"场景 [{name}] 查出 {len(rows)} 条符合条件的数据")
        
        # 1. 过滤出本次查询中未处理过的增量订单
        unprocessed = []
        for row in rows:
            order_key = str(row.get(order_key_field) or row.get("platformOrderId") or row.get("order_sn") or row.get("id") or list(row.values())[0])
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
                # 该订单所有 Action 执行成功，标记防重
                if all_success:
                    shop_name = str(row.get("店铺名称") or row.get("shopName") or "")
                    user_name = ActionHandler.get_shop_user_mapping(shop_name).get("user_name", "") if shop_name else ""
                    self.dedup_manager.mark_processed(name, order_key, shop_name=shop_name, user_name=user_name)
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
                other_success = True
                if single_actions:
                    for action in single_actions:
                        success = ActionHandler.execute(action, row, scenario_name=name, order_key=order_key)
                        if not success:
                            other_success = False

                # 最终成功判断
                is_final_success = feishu_success and web_batch_success and other_success

                if is_final_success:
                    shop_name = str(row.get("店铺名称") or row.get("shopName") or "")
                    user_name = ActionHandler.get_shop_user_mapping(shop_name).get("user_name", "") if shop_name else ""
                    self.dedup_manager.mark_processed(name, order_key, shop_name=shop_name, user_name=user_name)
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

    def run_all_enabled(self) -> List[Dict[str, Any]]:
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM scenarios WHERE enabled = 1")
        scenarios = [dict(r) for r in cursor.fetchall()]
        conn.close()

        results = []
        for sc in scenarios:
            res = self.run_scenario(sc)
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

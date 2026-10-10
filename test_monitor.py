import unittest
import os
import json
from dedup import DedupManager
from action_handler import ActionHandler

class TestOrderMonitor(unittest.TestCase):
    def setUp(self):
        self.test_file = "test_processed.json"
        if os.path.exists(self.test_file):
            os.remove(self.test_file)

    def tearDown(self):
        if os.path.exists(self.test_file):
            os.remove(self.test_file)

    def test_dedup(self):
        dedup = DedupManager(self.test_file)
        self.assertFalse(dedup.is_processed("scenario1", "ORD12345"))
        
        dedup.mark_processed("scenario1", "ORD12345")
        self.assertTrue(dedup.is_processed("scenario1", "ORD12345"))
        self.assertFalse(dedup.is_processed("scenario2", "ORD12345"))

    def test_action_handler_invalid(self):
        # 默认示例卡片 URL 应当被跳过而不是触发网络报错
        action = {
            "type": "feishu",
            "webhook_url": "https://open.feishu.cn/open-apis/bot/v2/hook/YOUR_WEBHOOK_TOKEN",
            "template": "Hello {order_sn}"
        }
        res = ActionHandler.execute(action, {"order_sn": "1001"}, "test_sc", "1001")
        self.assertFalse(res)

if __name__ == "__main__":
    unittest.main()

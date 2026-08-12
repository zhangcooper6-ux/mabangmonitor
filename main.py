import threading
import uvicorn
import time
import logging
from api_server import app
from monitor_engine import OrderMonitorEngine

logging.basicConfig(level=logging.INFO, format='%(asctime)s [%(levelname)s] %(name)s - %(message)s')
logger = logging.getLogger("OrderMonitor.AppMain")

def start_backend_scheduler():
    """启动独立线程运行 MySQL 定时扫描引擎"""
    logger.info("启动后台订单监控定时引擎...")
    engine = OrderMonitorEngine()
    engine.start_loop()

if __name__ == "__main__":
    # 启动后台守护进程进行数据库轮询
    t = threading.Thread(target=start_backend_scheduler, daemon=True)
    t.start()

    logger.info("启动 Web 前端与 RESTful API 服务 (http://127.0.0.1:8000)...")
    # 启动 Web 服务器
    uvicorn.run(app, host="0.0.0.0", port=8000)

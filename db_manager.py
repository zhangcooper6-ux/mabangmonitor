import pymysql
import logging
import json
from typing import List, Dict, Any, Tuple, Optional
from app_db import get_db

logger = logging.getLogger("OrderMonitor.DBManager")

class DBManager:
    """动态获取 SQLite 中保存的 MySQL 全局配置，进行数据库操作与测试"""
    @staticmethod
    def get_mysql_config() -> Dict[str, Any]:
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT value FROM sys_configs WHERE key = 'mysql_config'")
        row = cursor.fetchone()
        conn.close()
        if row and row['value']:
            return json.loads(row['value'])
        return {
            "host": "127.0.0.1",
            "port": 3306,
            "user": "root",
            "password": "",
            "database": "data_analysis",
            "charset": "utf8mb4"
        }

    @staticmethod
    def test_connection(config: Dict[str, Any]) -> Tuple[bool, str]:
        """校验 MySQL 连接连通性"""
        try:
            conn = pymysql.connect(
                host=config.get("host", "127.0.0.1"),
                port=int(config.get("port", 3306)),
                user=config.get("user", "root"),
                password=config.get("password", ""),
                database=config.get("database", ""),
                charset=config.get("charset", "utf8mb4"),
                connect_timeout=5
            )
            conn.close()
            return True, "数据库连接成功！"
        except Exception as e:
            return False, f"数据库连接失败: {str(e)}"

    @staticmethod
    def fetch_all(sql: str, custom_config: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        cfg = custom_config or DBManager.get_mysql_config()
        conn = None
        try:
            conn = pymysql.connect(
                host=cfg.get("host", "127.0.0.1"),
                port=int(cfg.get("port", 3306)),
                user=cfg.get("user", "root"),
                password=cfg.get("password", ""),
                database=cfg.get("database", ""),
                charset=cfg.get("charset", "utf8mb4"),
                cursorclass=pymysql.cursors.DictCursor
            )
            with conn.cursor() as cursor:
                cursor.execute(sql)
                results = cursor.fetchall()
                # 转换 datetime 等不可序列化对象为 str
                for row in results:
                    for k, v in row.items():
                        if v is not None and not isinstance(v, (str, int, float, bool, dict, list)):
                            row[k] = str(v)
                return results
        except Exception as e:
            logger.error(f"执行 SQL 失败: {e}\nSQL: {sql}")
            raise e
        finally:
            if conn:
                conn.close()

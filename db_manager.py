import pymysql
import logging
import json
from typing import List, Dict, Any, Tuple, Optional
from app_db import get_db

logger = logging.getLogger("OrderMonitor.DBManager")

class DBManager:
    """管理并连接多个 MySQL 数据源，执行查询与连通性测试"""

    @staticmethod
    def get_all_datasources() -> List[Dict[str, Any]]:
        """获取所有已配置的 MySQL 数据源"""
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM mysql_datasources ORDER BY is_default DESC, id ASC")
        rows = [dict(r) for r in cursor.fetchall()]
        conn.close()
        return rows

    @staticmethod
    def get_datasource_by_id(ds_id: Optional[int]) -> Optional[Dict[str, Any]]:
        """根据 ID 获取指定数据源"""
        if not ds_id:
            return None
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM mysql_datasources WHERE id = ?", (ds_id,))
        row = cursor.fetchone()
        conn.close()
        return dict(row) if row else None

    @staticmethod
    def get_default_datasource() -> Dict[str, Any]:
        """获取当前默认的 MySQL 数据源"""
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM mysql_datasources WHERE is_default = 1 LIMIT 1")
        row = cursor.fetchone()
        if not row:
            cursor.execute("SELECT * FROM mysql_datasources ORDER BY id ASC LIMIT 1")
            row = cursor.fetchone()
        conn.close()
        if row:
            return dict(row)
        return DBManager.get_mysql_config()

    @staticmethod
    def get_mysql_config() -> Dict[str, Any]:
        """兼容旧版单数据源全局读取"""
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT value FROM sys_configs WHERE key = 'mysql_config'")
        row = cursor.fetchone()
        conn.close()
        if row and row['value']:
            try:
                return json.loads(row['value'])
            except Exception:
                pass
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
    def fetch_all(sql: str, custom_config: Optional[Dict[str, Any]] = None, datasource_id: Optional[int] = None) -> List[Dict[str, Any]]:
        """
        执行 SQL 查询并返回字典列表。
        优先使用 custom_config，其次使用 datasource_id 对应的数据源，未指定时回退到默认数据源。
        """
        if custom_config:
            cfg = custom_config
        elif datasource_id:
            cfg = DBManager.get_datasource_by_id(datasource_id) or DBManager.get_default_datasource()
        else:
            cfg = DBManager.get_default_datasource()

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
            ds_name = cfg.get("name") or "默认数据源"
            ds_info = f"{cfg.get('host')}:{cfg.get('port')}/{cfg.get('database')}"
            logger.error(f"执行 SQL 失败 (数据源: [{ds_name}] {ds_info}): {e}\nSQL: {sql}")
            raise e
        finally:
            if conn:
                conn.close()

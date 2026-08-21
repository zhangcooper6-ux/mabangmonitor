import os
import datetime
import pandas as pd
import logging
from typing import List, Dict, Any, Tuple

logger = logging.getLogger("OrderMonitor.ExcelExporter")

EXPORTS_DIR = os.path.join(os.path.dirname(__file__), "static", "exports")
os.makedirs(EXPORTS_DIR, exist_ok=True)

class ExcelExporter:
    @staticmethod
    def generate_excel(scenario_name: str, rows: List[Dict[str, Any]]) -> Tuple[str, str]:
        """
        生成带有格式化的 Excel 文件，返回 (file_path, relative_url)
        """
        if not rows:
            return "", ""

        now_str = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        clean_scenario = "".join([c for c in scenario_name if c.isalnum() or c in ("_", "-")])
        filename = f"{clean_scenario}_{now_str}_{len(rows)}条.xlsx"
        file_path = os.path.join(EXPORTS_DIR, filename)

        # 清理/截断过长的字符串字段，防止单个单元格超出 Excel 32767 字符上限
        clean_rows = []
        for r in rows:
            clean_item = {}
            for k, v in r.items():
                if v is not None and isinstance(v, str) and len(v) > 32000:
                    clean_item[k] = v[:32000] + "...[内容超长已截断]"
                elif v is not None and isinstance(v, (dict, list)):
                    v_str = str(v)
                    clean_item[k] = v_str[:32000] + "...[内容超长已截断]" if len(v_str) > 32000 else v_str
                else:
                    clean_item[k] = v
            clean_rows.append(clean_item)

        try:
            df = pd.DataFrame(clean_rows)

            # 使用 openpyxl 引擎保存，设置自适应列宽
            with pd.ExcelWriter(file_path, engine="openpyxl") as writer:
                df.to_excel(writer, index=False, sheet_name="异常订单明细")
                worksheet = writer.sheets["异常订单明细"]

                # 简单样式调整：自动列宽
                for col in worksheet.columns:
                    max_len = 0
                    col_letter = col[0].column_letter
                    for cell in col:
                        val_str = str(cell.value or '')
                        # 处理中文字符长度问题
                        cell_len = sum(2 if ord(c) > 127 else 1 for c in val_str)
                        if cell_len > max_len:
                            max_len = cell_len
                    worksheet.column_dimensions[col_letter].width = min(max(max_len + 3, 12), 50)

            relative_url = f"/static/exports/{filename}"
            logger.info(f"成功导出 Excel 汇总文件: {file_path}")
            return file_path, relative_url
        except Exception as e:
            logger.error(f"生成 Excel 发生异常: {e}")
            return "", ""

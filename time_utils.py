import re
import datetime

def replace_time_placeholders(
    text: str,
    now_dt: datetime.datetime = None,
    last_time_str: str = "",
    incremental_fmt: str = "datetime"
) -> str:
    """
    通用时间动态占位符解析替换函数
    支持固定占位符: {last_time}, {NOW}, {NOW_DATE}, {TODAY_START}, {YESTERDAY_START}, {TIMESTAMP}, {TIMESTAMP_MS}
    支持通用正则模版:
      {PAST_<N><UNIT>}           : 如 {PAST_30M}, {PAST_1H}, {PAST_2H}, {PAST_6H}, {PAST_24H}, {PAST_7D}
      {TIMESTAMP_PAST_<N><UNIT>} : 如 {TIMESTAMP_PAST_1H}, {TIMESTAMP_PAST_24H}, {TIMESTAMP_PAST_30M}
      (单位支持: M=分钟, H=小时, D=天)
    """
    if not text or not isinstance(text, str):
        return text

    if now_dt is None:
        now_dt = datetime.datetime.now()

    today_start = now_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    yesterday_start = today_start - datetime.timedelta(days=1)

    def format_dt(dt: datetime.datetime, fmt: str) -> str:
        if fmt == "timestamp_sec":
            return str(int(dt.timestamp()))
        elif fmt == "timestamp_ms":
            return str(int(dt.timestamp() * 1000))
        elif fmt == "iso":
            return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        else:
            return dt.strftime("%Y-%m-%d %H:%M:%S")

    # 替换固定占位符
    formatted_now = format_dt(now_dt, incremental_fmt)
    text = text.replace("{NOW}", formatted_now)
    text = text.replace("{NOW_DATE}", now_dt.strftime("%Y-%m-%d"))
    text = text.replace("{TODAY_START}", today_start.strftime("%Y-%m-%d 00:00:00"))
    text = text.replace("{YESTERDAY_START}", yesterday_start.strftime("%Y-%m-%d 00:00:00"))
    text = text.replace("{TIMESTAMP}", str(int(now_dt.timestamp())))
    text = text.replace("{TIMESTAMP_MS}", str(int(now_dt.timestamp() * 1000)))

    # 处理 {last_time}
    if "{last_time}" in text:
        formatted_last_time = (last_time_str or "").strip()
        if formatted_last_time:
            try:
                dt_last = datetime.datetime.strptime(formatted_last_time, "%Y-%m-%d %H:%M:%S")
                formatted_last_time = format_dt(dt_last, incremental_fmt)
            except Exception:
                pass
        text = text.replace("{last_time}", formatted_last_time)

    # 动态匹配 {TIMESTAMP_PAST_<N><UNIT>} (M=分钟, H=小时, D=天)
    def replace_ts_past(match):
        val = int(match.group(1))
        unit = match.group(2).upper()
        if unit == "M":
            dt = now_dt - datetime.timedelta(minutes=val)
        elif unit == "H":
            dt = now_dt - datetime.timedelta(hours=val)
        elif unit == "D":
            dt = now_dt - datetime.timedelta(days=val)
        else:
            return match.group(0)
        return str(int(dt.timestamp()))

    text = re.sub(r'\{TIMESTAMP_PAST_(\d+)([MHDmhd])\}', replace_ts_past, text)

    # 动态匹配 {PAST_<N><UNIT>} (M=分钟, H=小时, D=天)
    def replace_past(match):
        val = int(match.group(1))
        unit = match.group(2).upper()
        if unit == "M":
            dt = now_dt - datetime.timedelta(minutes=val)
        elif unit == "H":
            dt = now_dt - datetime.timedelta(hours=val)
        elif unit == "D":
            dt = now_dt - datetime.timedelta(days=val)
        else:
            return match.group(0)
        return format_dt(dt, incremental_fmt)

    text = re.sub(r'\{PAST_(\d+)([MHDmhd])\}', replace_past, text)

    return text

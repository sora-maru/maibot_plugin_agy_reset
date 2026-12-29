import re
from datetime import datetime, timedelta

from .translator import BEIJING


DURATION = re.compile(r"([0-9]{1,5})\s*(天半|天|小时|分鐘|分钟|分|days?|hours?|hrs?|minutes?|mins?|[dhm])(?![a-z])", re.I)
CLOCK = re.compile(r"(?<![0-9])(?:(\d{4}-\d{1,2}-\d{1,2})\s+)?(\d{1,2})[:：](\d{2})(?!\d)\s*(am|pm)?", re.I)
PREFIX = re.compile(r"(?:quota\s+)?resets?\s+(?:at|in)\s*|(?:下次)?重置时间[：:]?\s*|将于\s*", re.I)


def parse_timer(value: str, now: int | None = None) -> tuple[int, str]:
    value = value.strip()
    if not value or len(value) > 200:
        raise ValueError("请填写不超过二百字的时间或限额文本。")
    current = datetime.now(BEIJING) if now is None else datetime.fromtimestamp(now, BEIJING)
    clock = CLOCK.search(value)
    if clock:
        date, hour_text, minute, period = clock.groups()
        hour = int(hour_text)
        if period:
            if not 1 <= hour <= 12:
                raise ValueError("十二小时制时间无效。")
            hour = hour % 12 + (12 if period.lower() == "pm" else 0)
        try:
            day = datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=BEIJING) if date else current
            due = day.replace(hour=hour, minute=int(minute), second=0, microsecond=0)
        except ValueError as error:
            raise ValueError("日期或时刻无效。") from error
        if not date and due <= current:
            due += timedelta(days=1)
        start, end = clock.span()
    else:
        matches = list(DURATION.finditer(value))
        if not matches or re.search(r"[-+.0-9]$", value[:matches[0].start()]):
            raise ValueError("无法识别时间，请使用 4h30m、90分钟 或 Reset at 18:30。")
        seconds = 0
        start = end = matches[0].start()
        for match in matches:
            if value[end:match.start()].strip():
                break
            unit = match[2].lower()
            factor = 86400 if unit.startswith(("天", "d")) else 3600 if unit.startswith(("小时", "h")) else 60
            seconds += int(match[1]) * factor + (43200 if unit == "天半" else 0)
            end = match.end()
        due = current + timedelta(seconds=seconds)
    if due <= current:
        raise ValueError("到期时间必须晚于当前时间。")
    before = PREFIX.sub("", value[:start]).strip()
    after = re.sub(r"^\s*(?:后\s*)?重置", "", value[end:]).strip()
    return int(due.timestamp()), " ".join(filter(None, (before, after)))


def parse_duration(value: str) -> int:
    return parse_timer(value, 0)[0]

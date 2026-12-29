import re
from calendar import monthrange
from datetime import datetime, timedelta, timezone

from .translator import BEIJING


DURATION = re.compile(r"([0-9]{1,5})\s*(天半|天|小时|分鐘|分钟|分|days?|hours?|hrs?|minutes?|mins?|[dhm])(?![a-z])", re.I)
CLOCK = re.compile(
    r"(?<![0-9])(?:(\d{4}-\d{1,2}-\d{1,2})[T\s]+)?(\d{1,2})[:：](\d{2})(?::(\d{2})(?:[.]\d+)?)?(?!\d)"
    r"(?:\s*(am|pm)\b)?(?:\s*(Z|UTC|[+-]\d{2}:?\d{2})(?![a-z0-9]))?", re.I,
)
PREFIX = re.compile(r"(?:quota\s+)?resets?\s+(?:at|in)\s*|(?:下次)?重置时间[：:]?\s*|将于\s*", re.I)


def parse_timer(value: str, now: int | None = None) -> tuple[int, str]:
    value = value.strip()
    if not value or len(value) > 200:
        raise ValueError("请填写不超过二百字的时间或限额文本。")
    current = datetime.now(BEIJING) if now is None else datetime.fromtimestamp(now, BEIJING)
    clock = CLOCK.search(value)
    matches = list(DURATION.finditer(value))
    if clock:
        date, hour_text, minute, second, period, zone = clock.groups()
        start, end = clock.span()
        wrapped = re.match(r"\s*[(（]\s*([a-zA-Z+_-][a-zA-Z0-9_./:+-]*)\s*[)）]", value[end:])
        if wrapped:
            if zone:
                raise ValueError("无法识别时区，请使用 UTC、Z 或数字时差。")
            zone = wrapped[1]
            end += wrapped.end()
        if matches or CLOCK.search(value, end):
            raise ValueError("时间表达式冲突，请只填写一个时长或时刻。")
        suffix = value[end:].strip()
        if re.match(r"(?:[A-Za-z]{1,8}\b|[A-Za-z_]+/|[+-]\d|:)", suffix) and not re.match(r"resets?\b", suffix, re.I):
            raise ValueError("无法识别时区，请使用北京时间、UTC、Z 或数字时差。")
        tz = BEIJING
        if zone:
            if zone.upper() in ("UTC", "Z"):
                tz = timezone.utc
            else:
                offset = re.fullmatch(r"(?:UTC)?([+-])([0-9]{1,2})(?::?([0-9]{2}))?", zone, re.I)
                if not offset:
                    raise ValueError("无法识别时区，请使用 UTC、Z 或数字时差。")
                hours, minutes = int(offset[2]), int(offset[3] or 0)
                if hours > 23 or minutes > 59:
                    raise ValueError("时区偏移无效。")
                delta = timedelta(hours=hours, minutes=minutes)
                tz = timezone(delta if offset[1] == "+" else -delta)
        hour = int(hour_text)
        if period:
            if not 1 <= hour <= 12:
                raise ValueError("十二小时制时间无效。")
            hour = hour % 12 + (12 if period.lower() == "pm" else 0)
        try:
            day = datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=tz) if date else current.astimezone(tz)
            due = day.replace(hour=hour, minute=int(minute), second=int(second or 0), microsecond=0)
        except ValueError as error:
            raise ValueError("日期或时刻无效。") from error
        if not date and due <= current:
            due += timedelta(days=1)
    else:
        if not matches or re.search(r"[-+.0-9]$", value[:matches[0].start()]):
            raise ValueError("无法识别时间，请使用 4h30m、90分钟 或 Reset at 18:30。")
        seconds = 0
        start = end = matches[0].start()
        for match in matches:
            if value[end:match.start()].strip().lower() not in ("", "and", ",", "，", ", and"):
                raise ValueError("多个时长之间请用空格、逗号或 and 连接。")
            unit = match[2].lower()
            factor = 86400 if unit.startswith(("天", "d")) else 3600 if unit.startswith(("小时", "h")) else 60
            seconds += int(match[1]) * factor + (43200 if unit == "天半" else 0)
            end = match.end()
        due = current + timedelta(seconds=seconds)
    if due <= current:
        raise ValueError("到期时间必须晚于当前时间。")
    limit_year = current.year + 10
    limit_day = min(current.day, monthrange(limit_year, current.month)[1])
    if due > current.replace(year=limit_year, day=limit_day):
        raise ValueError("到期时间超出支持范围，请设置在十年内。")
    before = PREFIX.sub("", value[:start]).strip()
    after = re.sub(r"^\s*(?:后\s*)?重置", "", value[end:]).strip()
    try:
        due_epoch = int(due.astimezone(BEIJING).timestamp())
        datetime.fromtimestamp(due_epoch, BEIJING)
    except (ValueError, OverflowError, OSError) as error:
        raise ValueError("时间超出支持范围。") from error
    return due_epoch, " ".join(filter(None, (before, after)))


def parse_duration(value: str) -> int:
    return parse_timer(value, 0)[0]

import re


UNITS = {"m": 60, "分钟": 60, "h": 3600, "小时": 3600, "d": 86400, "天": 86400}


def parse_duration(value: str) -> int:
    match = re.fullmatch(r"([1-9][0-9]{0,4}) *(m|分钟|h|小时|d|天)", value.strip().lower())
    if not match:
        raise ValueError("请填写正整数和时间单位，例如 30分钟、2h 或 1天。")
    return int(match[1]) * UNITS[match[2]]

import hashlib
import json
import re

import aiohttp

from .models import NormalizedEvent, SourceStatus


ENDPOINTS = {
    "status": "https://geminireset.com/api/v1/status.json",
    "resets": "https://geminireset.com/api/v1/resets.json",
    "monitor": "https://antigravityreset.org/api/reset-monitor",
}


def labels(value: object) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value if item]
    return [str(value)] if value else []


def normalize(item: dict, endpoint: str) -> NormalizedEvent:
    source = item if endpoint == "monitor" else item.get("source") or {}
    kind = "incident" if endpoint == "incident" else str(item["kind"])
    at = str(source.get("posted_at") or item.get("posted_at") or item.get("at") or item.get("started_at") or "")
    text = str(source.get("text") or item.get("text") or item.get("summary") or item.get("title") or "").strip()
    url = str(source.get("url") or item.get("url") or "")
    tweet = str(source.get("id") or "")
    if not re.fullmatch("[0-9]+", tweet):
        match = re.match(r"https?://(?:www[.])?(?:x|twitter)[.]com/[^/]+/status/([0-9]+)", url)
        tweet = match[1] if match else ""
    if tweet:
        key = f"x:{tweet}"
        url = url or f"https://x.com/i/status/{tweet}"
    else:
        identity = json.dumps([kind, at, item.get("title") or text], ensure_ascii=False)
        stable_id = item.get("id") or hashlib.sha256(identity.encode()).hexdigest()
        key = f"{kind}:{stable_id}"
    if not text:
        raise ValueError("公告缺少正文")
    return NormalizedEvent(dedup_key=key, kind=kind, at=at, text=text, url=url,
                           models=labels(item.get("models")), plans=labels(item.get("plans")),
                           verification=item.get("verification"))


def parse(endpoint: str, raw: bytes) -> list[NormalizedEvent]:
    payload = json.loads(raw.decode("utf-8"))
    if endpoint == "status":
        latest = payload["last_reset"]
        events = [normalize(latest, endpoint)] if latest else []
        incidents = payload["service_status"]["active_incidents"]
        if isinstance(incidents, list):
            events.extend(normalize(item, "incident") for item in incidents)
        return events
    records = payload[{"resets": "data", "monitor": "events"}[endpoint]]
    if not isinstance(records, list):
        raise ValueError("事件列表格式错误")
    return [normalize(item, endpoint) for item in records]


async def fetch(session: aiohttp.ClientSession, endpoint: str, timeout: int) -> tuple[SourceStatus, list[NormalizedEvent]]:
    try:
        async with session.get(ENDPOINTS[endpoint], timeout=aiohttp.ClientTimeout(total=timeout)) as response:
            response.raise_for_status()
            events = parse(endpoint, await response.read())
    except (aiohttp.ClientError, TimeoutError, ValueError, LookupError, TypeError, AttributeError) as error:
        return SourceStatus(endpoint=endpoint, ok=False, error=type(error).__name__), []
    return SourceStatus(endpoint=endpoint, ok=True), events

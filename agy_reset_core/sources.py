import hashlib
import json
import re
import time
from datetime import datetime, timezone

import aiohttp

from .models import NormalizedEvent, SourceStatus, timestamp


URL_FIELDS = {"status": "geminireset_status_url", "resets": "geminireset_resets_url", "monitor": "antigravityreset_url"}
KINDS = {"announced": "reset", "reset": "reset", "confirmed": "reset", "promise": "promise",
         "promised": "promise", "limit": "limit", "limit_change": "limit"}


def event_time(event: NormalizedEvent) -> float:
    try:
        when = datetime.fromisoformat(event.at.replace("Z", "+00:00"))
        return (when if when.tzinfo else when.replace(tzinfo=timezone.utc)).timestamp()
    except (ValueError, OverflowError, OSError):
        return 0


def labels(value: object) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value if item]
    return [str(value)] if value else []


def source_name(endpoint: str) -> str:
    return "antigravityreset" if endpoint == "monitor" else "geminireset"


def normalize(item: dict, endpoint: str, kind: str = "") -> NormalizedEvent:
    source = item.get("source")
    source = source if isinstance(source, dict) else {}
    kind = kind or KINDS[item["kind"]]
    at = str(source.get("posted_at") or item.get("posted_at") or item.get("at") or item.get("started_at") or "")
    title = str(item.get("title") or item.get("name") or "")
    text = str(source.get("text") or item.get("text") or item.get("summary") or item.get("description")
               or title or item.get("id") or "").strip()
    url = str(source.get("url") or item.get("url") or "")
    tweet = ""
    if kind != "incident":
        candidate = str(source.get("id") or "")
        event_id = str(item.get("id") or "")
        match = re.search(r"(?:x|twitter)[.]com/[^/]+/status/([0-9]+)", url)
        if re.fullmatch("[0-9]+", candidate):
            tweet = candidate
        elif re.fullmatch("[0-9]{15,22}", event_id):
            tweet = event_id
        elif match:
            tweet = match[1]
    if tweet:
        key = f"x:{tweet}"
        url = url or f"https://x.com/i/status/{tweet}"
    else:
        identity = json.dumps([kind, at, title or text], ensure_ascii=False)
        stable_id = item.get("id") or hashlib.sha256(identity.encode()).hexdigest()[:12]
        key = f"{kind}:{stable_id}"
    if not text:
        raise ValueError("公告缺少正文")
    return NormalizedEvent(
        dedup_key=key, kind=kind, at=at, text=text, url=url, title=title, tweet_id=tweet,
        author=str(source.get("author") or item.get("author") or ""), sources=[source_name(endpoint)],
        seen_at=timestamp(), limit_change=str(item.get("limit_change") or ""), rollout=str(item.get("rollout") or ""),
        models=labels(item.get("models")), plans=labels(item.get("plans")), verification=item.get("verification"),
    )


def parse(endpoint: str, raw: bytes, meta: dict | None = None) -> list[NormalizedEvent]:
    payload = json.loads(raw.decode("utf-8", errors="replace"))
    if not isinstance(payload, dict):
        raise ValueError("上游响应格式错误")
    if meta is None:
        meta = {}
    for name in ("monitor", "webhook", "classifier", "stats", "service_status"):
        if isinstance(payload.get(name), dict):
            meta[name] = payload[name]
    events = []
    if endpoint == "status":
        latest = payload["last_reset"]
        if latest:
            events.append(normalize(latest, endpoint, "reset"))
        promises = payload.get("pending_promises") or []
        for item in promises:
            events.append(normalize({"text": item} if isinstance(item, str) else item, endpoint, "promise"))
        meta["pending_promises"] = [event.dedup_key for event in events if event.kind == "promise"]
        incidents = meta.get("service_status", {}).get("active_incidents") or []
        if isinstance(incidents, (dict, str)):
            incidents = [incidents]
        if isinstance(incidents, list):
            for item in incidents:
                events.append(normalize({"text": item} if isinstance(item, str) else item, endpoint, "incident"))
    else:
        records = payload[{"resets": "data", "monitor": "events"}[endpoint]]
        if not isinstance(records, list):
            raise ValueError("事件列表格式错误")
        for item in records:
            if isinstance(item, dict) and item.get("kind") in KINDS:
                events.append(normalize(item, endpoint))
    return events


async def fetch(session: aiohttp.ClientSession, endpoint: str, settings) -> tuple[SourceStatus, list[NormalizedEvent]]:
    start = time.monotonic()
    status = SourceStatus(endpoint=endpoint, source_name=source_name(endpoint), ok=False)
    events = []
    try:
        async with session.get(getattr(settings, URL_FIELDS[endpoint]), proxy=settings.proxy_url.strip() or None,
                               timeout=aiohttp.ClientTimeout(total=settings.timeout_seconds)) as response:
            response.raise_for_status()
            events = parse(endpoint, await response.read(), status.meta)
        status.ok = True
        status.event_count = len(events)
    except Exception as error:
        status.error = type(error).__name__
    status.checked_at = timestamp()
    status.last_success_at = status.checked_at if status.ok else ""
    status.latency_ms = int((time.monotonic() - start) * 1000)
    return status, events

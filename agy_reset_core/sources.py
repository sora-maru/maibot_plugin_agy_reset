import hashlib
import json
import math
import re
import time
from datetime import datetime, timezone
from itertools import islice
from urllib.parse import urlsplit

import aiohttp
from yarl import URL

from .models import NormalizedEvent, SourceStatus, timestamp


URL_FIELDS = {"status": "geminireset_status_url", "resets": "geminireset_resets_url", "monitor": "antigravityreset_url"}
KINDS = {"announced": "reset", "reset": "reset", "confirmed": "reset", "promise": "promise",
         "promised": "promise", "limit": "limit", "limit_change": "limit"}


def valid_http_url(value: str) -> bool:
    if not isinstance(value, str) or re.search(r"[\s\x00-\x1f\x7f-\x9f\\]", value):
        return False
    try:
        parts = urlsplit(value)
        host = parts.hostname
        if parts.scheme not in ("http", "https") or not host or parts.port == 0:
            return False
        if ":" in host:
            return True
        url = URL(value)
        if not url.host or not url.raw_host:
            return False
        domain = url.raw_host.removesuffix(".")
        return len(domain) <= 253 and all(
            re.fullmatch(r"(?!-)[a-zA-Z0-9-]{1,63}(?<!-)", label) for label in domain.split(".")
        )
    except ValueError:
        return False


def bounded_json(value, *, max_nodes=2000, max_depth=6):
    remaining = max_nodes

    def visit(item, depth):
        nonlocal remaining
        remaining -= 1
        if isinstance(item, str):
            return item[:2048]
        if isinstance(item, float) and not math.isfinite(item):
            return None
        if not isinstance(item, (dict, list)):
            return item
        if depth >= max_depth:
            return None
        if isinstance(item, dict):
            return {str(key)[:64]: visit(child, depth + 1)
                    for key, child in islice(item.items(), 100) if remaining > 0}
        return [visit(child, depth + 1) for child in item[:100] if remaining > 0]

    return visit(value, 0)


def parse_time(value: str) -> datetime:
    when = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def event_time(event: NormalizedEvent) -> float:
    try:
        return (parse_time(event.at) - datetime(1970, 1, 1, tzinfo=timezone.utc)).total_seconds()
    except (ValueError, TypeError, AttributeError, OverflowError, OSError):
        return 0


def labels(value: object) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value if item]
    return [str(value)] if value else []


def source_name(endpoint: str) -> str:
    return "antigravityreset" if endpoint == "monitor" else "geminireset"


def normalize(item: dict, endpoint: str, kind: str = "") -> NormalizedEvent:
    if not isinstance(item, dict):
        raise ValueError("事件记录格式错误")
    source = item.get("source")
    if source is not None and not isinstance(source, dict):
        raise ValueError("原帖格式错误")
    source = source or {}
    for record in (item, source):
        for field in ("text", "summary", "description", "title", "name", "url", "at", "posted_at", "started_at"):
            if record.get(field) is not None and not isinstance(record[field], str):
                raise ValueError("事件字段格式错误")
        if record.get("id") is not None and type(record["id"]) not in (str, int):
            raise ValueError("事件编号格式错误")
    for field in ("models", "plans"):
        value = item.get(field)
        if value is not None and not (isinstance(value, str) or isinstance(value, list) and all(isinstance(label, str) for label in value)):
            raise ValueError("事件范围格式错误")
    kind = kind or KINDS[item["kind"]]
    at = str(source.get("posted_at") or item.get("posted_at") or item.get("at") or item.get("started_at") or "")
    title = str(item.get("title") or item.get("name") or "")
    text = str(source.get("text") or item.get("text") or item.get("summary") or item.get("description")
               or title or "").strip()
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
        models=labels(item.get("models")), plans=labels(item.get("plans")), verification=bounded_json(item.get("verification")),
    )


def parse(endpoint: str, raw: bytes, meta: dict | None = None) -> list[NormalizedEvent]:
    payload = json.loads(raw.decode("utf-8", errors="replace"))
    if not isinstance(payload, dict):
        raise ValueError("上游响应格式错误")
    if meta is None:
        meta = {}
    for name in ("monitor", "webhook", "classifier", "stats"):
        if isinstance(payload.get(name), dict):
            meta[name] = bounded_json(payload[name], max_depth=5)
    events = []
    skipped = 0

    def append(item, kind=""):
        nonlocal skipped
        try:
            if isinstance(item, str) and kind in ("promise", "incident"):
                item = {"text": item}
            events.append(normalize(item, endpoint, kind))
        except (ValueError, TypeError, KeyError, AttributeError):
            skipped += 1

    if endpoint == "status":
        latest = payload["last_reset"]
        if latest is not None:
            append(latest, "reset")
        promises = payload.get("pending_promises") or []
        for item in promises if isinstance(promises, list) else [promises]:
            append(item, "promise")
        meta["pending_promises"] = [event.dedup_key for event in events if event.kind == "promise"][:100]
        service = payload.get("service_status")
        if isinstance(service, dict):
            incidents = service.get("active_incidents") or []
            for item in incidents if isinstance(incidents, list) else [incidents]:
                append(item, "incident")
            healthy = service.get("ok")
            checked = service.get("checked_at")
            meta["service_status"] = {
                "ok": healthy if isinstance(healthy, bool) else None,
                "checked_at": checked[:64] if isinstance(checked, str) else "",
                "active_incidents": [event.text[:256] for event in events if event.kind == "incident"][:100],
            }
    else:
        records = payload[{"resets": "data", "monitor": "events"}[endpoint]]
        if not isinstance(records, list):
            raise ValueError("事件列表格式错误")
        for item in records:
            append(item)
    if skipped:
        meta["skipped_records"] = skipped
    return events


class ResponseRejected(ValueError):
    pass


async def fetch(session: aiohttp.ClientSession, endpoint: str, settings) -> tuple[SourceStatus, list[NormalizedEvent]]:
    start = time.monotonic()
    status = SourceStatus(endpoint=endpoint, source_name=source_name(endpoint), ok=False)
    events = []
    try:
        url = getattr(settings, URL_FIELDS[endpoint])
        proxy = settings.proxy_url
        if not valid_http_url(url):
            raise ResponseRejected("监控地址无效，仅支持 HTTP 或 HTTPS。")
        if proxy != "" and not valid_http_url(proxy):
            raise ResponseRejected("代理地址无效，仅支持 HTTP 或 HTTPS。")
        async with session.get(url, proxy=proxy or None, allow_redirects=True, max_redirects=3,
                               timeout=aiohttp.ClientTimeout(total=settings.timeout_seconds)) as response:
            if not valid_http_url(str(response.url)):
                raise ResponseRejected("重定向地址无效，仅支持 HTTP 或 HTTPS。")
            response.raise_for_status()
            limit = settings.max_response_bytes
            length = response.headers.get("Content-Length")
            if length is not None and int(length) > limit:
                raise ResponseRejected(f"响应声明长度超过上限（{limit} 字节）。")
            body = bytearray()
            async for chunk in response.content.iter_chunked(65536):
                if len(body) + len(chunk) > limit:
                    raise ResponseRejected(f"响应体积超过上限（{limit} 字节）。")
                body.extend(chunk)
            events = parse(endpoint, body, status.meta)
        status.event_count = len(events)
        skipped = status.meta.get("skipped_records", 0)
        if not events and skipped:
            status.error = f"全部 {skipped} 条记录解析失败"
        else:
            status.ok = True
    except ResponseRejected as error:
        status.error = str(error)
    except Exception as error:
        status.error = type(error).__name__
    status.checked_at = timestamp()
    status.last_success_at = status.checked_at if status.ok else ""
    status.latency_ms = int((time.monotonic() - start) * 1000)
    return status, events

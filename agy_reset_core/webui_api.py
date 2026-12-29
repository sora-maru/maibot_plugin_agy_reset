import asyncio
import json
import time
from uuid import uuid4

from .commands import ordered, report_text
from .models import NormalizedEvent, Subscription
from .service import ResetService, event_types as parse_types, stream_id_of
from .translator import format_notice


PAGE_LIMIT = 128 * 1024
JOB_LIMIT = 16
JOB_TIMEOUT = 150
JOB_WAIT = 5


def compact(value, depth=0):
    if isinstance(value, str):
        return value[:2048]
    if isinstance(value, (dict, list)) and depth >= 5:
        return None
    if isinstance(value, dict):
        return {str(key)[:64]: compact(item, depth + 1) for key, item in list(value.items())[:32]}
    if isinstance(value, list):
        return [compact(item, depth + 1) for item in value[:16]]
    return value


def page(records, offset):
    if type(offset) is not int or offset < 0:
        raise ValueError("分页位置无效。")
    items = []
    used = 0
    for record in records[offset:]:
        data = record if isinstance(record, dict) else record.model_dump(mode="json")
        item = compact(data)
        size = len(json.dumps(item))
        if size > PAGE_LIMIT:
            item = {key: value for key, value in item.items() if key in (
                "kind", "text", "title", "url", "stream_id", "timer_id", "label", "status", "user_id", "group_id")}
            item = {key: value[:512] for key, value in item.items() if isinstance(value, str)}
            item.update(sources=[], truncated=True)
            size = len(json.dumps(item))
        if used + size + 2 > PAGE_LIMIT:
            break
        used += size + 2
        items.append(item)
    next_offset = offset + len(items)
    return {"items": items, "next_offset": next_offset if next_offset < len(records) else None}


def checked(value: str, length: int, required: bool = True) -> str:
    if not isinstance(value, str) or len(value) > length or (required and not value.strip()):
        raise ValueError("参数为空或长度超出限制。")
    return value.strip()


def target(stream_id, platform, user_id, group_id, label="") -> Subscription:
    return Subscription(stream_id=checked(stream_id, 128), platform=checked(platform, 32),
                        user_id=checked(user_id, 64, False), group_id=checked(group_id, 64, False),
                        label=checked(label, 100, False), chat_type="group" if group_id.strip() else "private")


class WebUI:
    def __init__(self, service: ResetService):
        self.service = service

    def _expire(self):
        jobs = self.service.web_jobs
        for key, job in list(jobs.items()):
            if job["expires"] <= time.monotonic():
                del jobs[key]

    def status(self) -> dict:
        self._expire()
        state = self.service.state
        settings = self.service.settings
        data = {
            "jobs": {key: job["result"] for key, job in self.service.web_jobs.items()},
            "running": self.service.session is not None,
            "baseline_complete": state.baseline_complete,
            "interval_seconds": settings.monitor.interval_seconds,
            "geminireset": settings.monitor.geminireset_enabled,
            "antigravityreset": settings.monitor.antigravityreset_enabled,
            "sources": {key: value.model_dump(mode="json", exclude={"meta"}) for key, value in state.sources.items()},
            "stats": compact(state.stats), "service_status": compact(state.service_status),
            "translator_status": state.translator_status, "ai_enabled": settings.ai_translation.enabled,
            "subscriptions": len(state.subscriptions), "timers": len(state.timers),
            "pending_deliveries": len(state.pending_deliveries),
            "default_event_types": settings.notification.default_event_types,
        }

        if len(json.dumps(data)) > 224 * 1024:
            data["stats"] = {}
            healthy = state.service_status.get("ok")
            data["service_status"] = {"ok": healthy if isinstance(healthy, bool) else None, "truncated": True}
        if len(json.dumps(data)) > 224 * 1024:
            data.update(sources={}, translator_status={}, default_event_types=[])
        return data

    def events(self, offset=0) -> dict:
        return page(ordered(self.service.state), offset)

    def subscriptions(self, offset=0) -> dict:
        return page(list(self.service.state.subscriptions.values()), offset)

    def timers(self, offset=0) -> dict:
        return page(sorted(self.service.state.timers.values(), key=lambda item: item.due_at), offset)

    async def streams(self, scope: str, platform: str, group_id: str = "", offset: int = 0) -> dict:
        if scope not in ("all", "group", "private"):
            raise ValueError("会话类型无效")
        platform = checked(platform, 32)
        group = checked(group_id, 64, False)
        chat = self.service.ctx.chat
        if group:
            stream = await chat.get_stream_by_group_id(group, platform)
            records = [{"stream_id": stream_id_of(stream), "group_id": group}] if stream_id_of(stream) else []
        else:
            lookup = {"all": chat.get_all_streams, "group": chat.get_group_streams, "private": chat.get_private_streams}
            records = await lookup[scope](platform) or []
        return page(records, offset)

    async def run_job(self, operation) -> dict:
        self._expire()
        jobs = self.service.web_jobs
        if len(jobs) >= JOB_LIMIT:
            finished = next((key for key, job in jobs.items() if not job["result"].get("pending")), None)
            if not finished:
                raise ValueError("后台任务繁忙，请稍后重试。")
            del jobs[finished]
        job_id = uuid4().hex
        job = {"expires": time.monotonic() + JOB_TIMEOUT + 30, "result": {"pending": True, "job_id": job_id}}

        async def run():
            try:
                async with asyncio.timeout(JOB_TIMEOUT):
                    result = await operation()
            except TimeoutError:
                result = {"ok": False, "message": "操作超时，请稍后重试。"}
            except Exception as error:
                result = {"ok": False, "message": type(error).__name__}
            if len(json.dumps(result)) > 12 * 1024:
                result = {"ok": False, "message": "操作结果过大，请刷新后查看。"}
            job["result"] = {**result, "job_id": job_id}

        task = self.service.spawn(run())
        jobs[job_id] = job
        await asyncio.wait({task}, timeout=JOB_WAIT)
        if task.done():
            jobs.pop(job_id, None)
        return job["result"]

    async def refresh(self) -> dict:
        async def pull():
            report = await self.service.poll_once()
            if "endpoints" in report:
                report["summary"] = report_text(report)
            return report

        return await self.run_job(pull)

    async def test_translation(self) -> dict:
        return await self.run_job(self._preview)

    async def _preview(self) -> dict:
        event = NormalizedEvent(dedup_key="test:" + uuid4().hex, kind="reset", text="Quota reset announced for eligible users.")
        settings = self.service.settings.ai_translation
        translator = self.service.translator
        result = await translator.translate(event, settings)
        translator.results.pop(event.dedup_key, None)
        self.service.save()
        return {"ok": not result.degraded, "text": format_notice(event, result, settings.include_original_text)[:900]}

    async def subscribe(self, stream_id, platform, group_id, label, user_id, event_types, enabled) -> dict:
        item = target(stream_id, platform, user_id, group_id, label)
        if not isinstance(enabled, bool):
            raise ValueError("开关类型错误。")
        item.enabled = enabled
        item.event_types = parse_types(checked(event_types, 100, False), self.service.settings.notification.default_event_types)
        self.service.subscribe(item)
        await self.service.flush()
        return {"ok": True}

    async def unsubscribe(self, stream_id) -> dict:
        self.service.unsubscribe(checked(stream_id, 128))
        await self.service.flush()
        return {"ok": True}

    async def timer(self, stream_id, user_id, duration, platform, group_id, label, repeat_daily, timer_id=None) -> dict:
        if not isinstance(repeat_daily, bool):
            raise ValueError("重复类型错误。")
        item = self.service.set_timer(target(stream_id, platform, user_id, group_id), checked(duration, 200, timer_id is None),
                                      checked(label, 100, False), repeat_daily, checked(timer_id, 64) if timer_id is not None else "")
        await self.service.flush()
        return {"ok": True, "timer_id": item.timer_id}

    async def cancel_timer(self, timer_id) -> dict:
        self.service.cancel_timer(checked(timer_id, 64))
        await self.service.flush()
        return {"ok": True}

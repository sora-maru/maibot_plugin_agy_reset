import asyncio
from uuid import uuid4

from .commands import ordered
from .models import NormalizedEvent, Subscription
from .service import ResetService, event_types as parse_types, stream_id_of
from .translator import format_notice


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

    def status(self) -> dict:
        state = self.service.state
        settings = self.service.settings
        return {
            "jobs": dict(self.service.web_jobs),
            "running": self.service.session is not None,
            "baseline_complete": state.baseline_complete,
            "interval_seconds": settings.monitor.interval_seconds,
            "geminireset": settings.monitor.geminireset_enabled,
            "antigravityreset": settings.monitor.antigravityreset_enabled,
            "sources": {key: value.model_dump(mode="json") for key, value in state.sources.items()},
            "stats": state.stats, "service_status": state.service_status,
            "translator_status": state.translator_status, "ai_enabled": settings.ai_translation.enabled,
            "subscriptions": len(state.subscriptions), "timers": len(state.timers),
            "pending_deliveries": len(state.pending_deliveries),
            "default_event_types": settings.notification.default_event_types,
        }

    def events(self) -> dict:
        return {"items": [item.model_dump(mode="json") for item in ordered(self.service.state)]}

    def subscriptions(self) -> dict:
        return {"items": [item.model_dump(mode="json") for item in self.service.state.subscriptions.values()]}

    def timers(self) -> dict:
        records = sorted(self.service.state.timers.values(), key=lambda item: item.due_at)
        return {"items": [item.model_dump(mode="json") for item in records]}

    async def streams(self, scope: str, platform: str, group_id: str = "") -> dict:
        if group_id:
            group = checked(group_id, 64)
            stream = await self.service.ctx.chat.get_stream_by_group_id(group, checked(platform, 32))
            return {"items": [{"stream_id": stream_id_of(stream), "group_id": group}] if stream_id_of(stream) else []}
        chat = self.service.ctx.chat
        lookup = {"all": chat.get_all_streams, "group": chat.get_group_streams, "private": chat.get_private_streams}
        if scope not in lookup:
            raise ValueError("会话类型无效")
        return {"items": await lookup[scope](checked(platform, 32)) or []}

    async def run_job(self, name, operation) -> dict:
        jobs = self.service.web_jobs
        if jobs.get(name, {}).get("pending"):
            return jobs[name]
        jobs[name] = {"pending": True}

        async def run():
            try:
                jobs[name] = await operation()
            except Exception as error:
                jobs[name] = {"ok": False, "message": type(error).__name__}

        task = self.service.spawn(run())
        await asyncio.wait({task}, timeout=5)
        return jobs[name]

    async def refresh(self) -> dict:
        return await self.run_job("refresh", self.service.poll_once)

    async def test_translation(self) -> dict:
        return await self.run_job("test_translation", self._preview)

    async def _preview(self) -> dict:
        event = NormalizedEvent(dedup_key="test:" + uuid4().hex, kind="reset", text="Quota reset announced for eligible users.")
        settings = self.service.settings.ai_translation
        translator = self.service.translator
        result = await translator.translate(event, settings)
        translator.tasks.pop(event.dedup_key, None)
        self.service.save()
        return {"ok": not result.degraded, "text": format_notice(event, result, settings.include_original_text)}

    def subscribe(self, stream_id, platform, group_id, label, user_id, event_types, enabled) -> dict:
        item = target(stream_id, platform, user_id, group_id, label)
        if not isinstance(enabled, bool):
            raise ValueError("开关类型错误。")
        item.enabled = enabled
        item.event_types = parse_types(event_types, self.service.settings.notification.default_event_types)
        self.service.subscribe(item)
        return {"ok": True}

    def unsubscribe(self, stream_id) -> dict:
        self.service.unsubscribe(checked(stream_id, 128))
        return {"ok": True}

    def timer(self, stream_id, user_id, duration, platform, group_id, label, repeat_daily, timer_id=None) -> dict:
        if not isinstance(repeat_daily, bool):
            raise ValueError("重复类型错误。")
        item = self.service.set_timer(target(stream_id, platform, user_id, group_id), checked(duration, 200, timer_id is None),
                                      checked(label, 100, False), repeat_daily, checked(timer_id, 64) if timer_id is not None else "")
        return {"ok": True, "timer_id": item.timer_id}

    def cancel_timer(self, timer_id) -> dict:
        self.service.cancel_timer(checked(timer_id, 64))
        return {"ok": True}

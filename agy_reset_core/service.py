from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import aiohttp
from maibot_sdk import PluginContext

from .models import NormalizedEvent, PluginState, Subscription, TimerItem
from .sources import fetch
from .translator import Translator

if TYPE_CHECKING:
    if __package__ == "agy_reset_core":
        from config import AgyResetConfig
    else:
        from ..config import AgyResetConfig


class ResetService:
    def __init__(self, ctx: PluginContext, settings: AgyResetConfig):
        self.ctx = ctx
        self.settings = settings
        self.state = PluginState()
        self.translator = Translator(ctx)
        self._round_lock = asyncio.Lock()
        self._dedup_lock = asyncio.Lock()
        self._pending: set[asyncio.Task] = set()

    async def poll_once(self, session: aiohttp.ClientSession) -> None:
        async with self._round_lock:
            monitor = self.settings.monitor
            endpoints = ["status", "resets"] if monitor.geminireset_enabled else []
            if monitor.antigravityreset_enabled:
                endpoints.append("monitor")
            silent = monitor.silent_baseline_on_first_run and not self.state.baseline_complete
            requests = [asyncio.create_task(fetch(session, name, monitor.timeout_seconds)) for name in endpoints]
            succeeded = False
            try:
                for completed in asyncio.as_completed(requests):
                    status, events = await completed
                    self.state.sources[status.endpoint] = status
                    if status.ok:
                        succeeded = True
                        for event in events:
                            await self.accept(event, silent)
                if succeeded:
                    self.state.baseline_complete = True
            finally:
                for task in requests:
                    task.cancel()
                await asyncio.gather(*requests, return_exceptions=True)

    async def accept(self, event: NormalizedEvent, silent: bool) -> None:
        async with self._dedup_lock:
            existing = self.state.events.get(event.dedup_key)
            if existing:
                existing.enrich(event)
                return
            self.state.events[event.dedup_key] = event
            targets = tuple(self.state.subscriptions)
        if not silent and targets and self.settings.notification.enabled:
            task = asyncio.create_task(self.notify(event, targets))
            self._pending.add(task)
            task.add_done_callback(self._pending.discard)

    async def notify(self, event: NormalizedEvent, targets: tuple[str, ...]) -> None:
        result = await self.translator.translate(event, self.settings.ai_translation)
        lines = [result.text, f"事件时间：{event.at or '未说明'}", f"模型：{'、'.join(event.models) or '未说明'}",
                 f"套餐：{'、'.join(event.plans) or '未说明'}", event.url]
        if result.degraded:
            lines.append("翻译连续两次失败，已直发原文。")
        message = "\n".join(filter(None, lines))
        await asyncio.gather(*(self.ctx.send.text(message, stream) for stream in targets), return_exceptions=True)

    async def resolve_target(self, target: Subscription):
        chat = self.ctx.chat
        if target.group_id:
            stream = await chat.get_stream_by_group_id(target.group_id, target.platform)
        elif target.user_id:
            stream = await chat.get_stream_by_user_id(target.user_id, target.platform)
        else:
            raise ValueError("缺少目标群号或用户编号")
        return stream or await chat.open_session(
            platform=target.platform, chat_type="group" if target.group_id else "private",
            group_id=target.group_id, user_id="" if target.group_id else target.user_id,
        )

    def due_timers(self, now: int) -> list[TimerItem]:
        if not self.settings.timer.enabled:
            return []
        return [item for item in self.state.timers.values() if item.due_at <= now]

    async def remind(self, timer: TimerItem) -> bool:
        target = timer.target
        if target.group_id and target.user_id and self.settings.timer.mention_in_group:
            await self.ctx.send.custom("at", target.user_id, target.stream_id)
        return bool(await self.ctx.send.text("额度倒计时已结束，请查看 Settings → Usage 或 /usage。", target.stream_id))

    async def close(self) -> None:
        for task in self._pending:
            task.cancel()
        await asyncio.gather(*self._pending, return_exceptions=True)
        await self.translator.close()

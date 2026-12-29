from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime
from pathlib import Path
from uuid import uuid4

import aiohttp
from maibot_sdk import PluginContext

from .models import TYPES, NormalizedEvent, PluginState, SourceStatus, Subscription, TimerItem, timestamp
from .sources import event_time, fetch, source_name
from .storage import StateStore
from .timer_parser import parse_timer
from .translator import Translator, format_notice


logger = logging.getLogger(__name__)


def stream_id_of(stream) -> str:
    if isinstance(stream, str):
        return stream
    if isinstance(stream, dict) and stream.get("success") is not False:
        return str(stream.get("stream_id") or stream.get("session_id") or stream_id_of(stream.get("stream")))
    return ""


def event_types(value, defaults) -> list[str]:
    if value is None or value == "":
        value = defaults
    if isinstance(value, str):
        value = list(TYPES) if value.strip() in ("全部", "all") else value.replace(",", " ").split()
    if not isinstance(value, list) or not value or any(not isinstance(item, str) or item not in TYPES for item in value):
        raise ValueError("请选择全部或以下事件类型：reset、promise、limit、incident。")
    return list(dict.fromkeys(value))


class ResetService:
    def __init__(self, ctx: PluginContext, settings, path: Path | None = None):
        self.ctx = ctx
        self.settings = settings
        self.store = StateStore(path) if path else None
        self.state = self.store.load() if self.store else PluginState()
        for timer in self.state.timers.values():
            if timer.status == "sending":
                timer.status = "pending"
        self.translator = Translator(ctx, self.state.translator_status)
        self._round_lock = asyncio.Lock()
        self._dedup_lock = asyncio.Lock()
        self._workers: dict[str, asyncio.Task] = {}
        self.tasks: set[asyncio.Task] = set()
        self.session: aiohttp.ClientSession | None = None
        self.web_jobs: dict[str, dict] = {}
        self._writer: asyncio.Task | None = None
        self._dirty = False

    def save(self) -> None:
        if not self.store:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self.store.save(self.state)
            return
        self._dirty = True
        if self._writer is None or self._writer.done():
            self._writer = loop.create_task(self._write_snapshots())
            self._writer.add_done_callback(self._finished)

    async def _write_snapshots(self) -> None:
        while self._dirty:
            self._dirty = False
            snapshot = self.state.model_copy(deep=True)
            await asyncio.to_thread(self.store.save, snapshot)

    async def flush(self) -> None:
        if self._writer:
            await asyncio.shield(self._writer)

    def spawn(self, coroutine) -> asyncio.Task:
        task = asyncio.create_task(coroutine)
        self.tasks.add(task)
        task.add_done_callback(self._finished)
        return task

    def _finished(self, task: asyncio.Task) -> None:
        self.tasks.discard(task)
        if not task.cancelled() and task.exception():
            logger.error("额度提醒后台任务异常", exc_info=task.exception())

    def start(self) -> None:
        if self.settings.plugin.enabled and self.session is None:
            self.session = aiohttp.ClientSession()
            self.spawn(self._loop(True))
            self.spawn(self._loop(False))

    async def _loop(self, monitor: bool) -> None:
        while True:
            try:
                if monitor:
                    await self.poll_once()
                else:
                    self.kick_deliveries()
                    await self.check_timers()
            except Exception:
                logger.exception("监控或提醒检查失败")
            await asyncio.sleep(self.settings.monitor.interval_seconds if monitor else self.settings.timer.check_interval_seconds)

    async def reload(self, settings) -> None:
        await self.close()
        self.settings = settings
        self.start()

    async def close(self) -> None:
        for task in tuple(self.tasks):
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        for item in self.state.timers.values():
            if item.status == "sending":
                item.status = "pending"
        self.tasks.clear()
        self.web_jobs.clear()
        self._workers.clear()
        await self.translator.close()
        if self.session is not None:
            await self.session.close()
            self.session = None
        self.save()
        await self.flush()

    async def poll_once(self, session: aiohttp.ClientSession | None = None) -> dict:
        async with self._round_lock:
            if not self.settings.plugin.enabled:
                raise ValueError("插件已关闭")
            monitor = self.settings.monitor
            endpoints = ["status", "resets"] if monitor.geminireset_enabled else []
            if monitor.antigravityreset_enabled:
                endpoints.append("monitor")
            silent = monitor.silent_baseline_on_first_run and not self.state.baseline_complete

            async def request(endpoint):
                try:
                    return await fetch(session or self.session, endpoint, monitor)
                except Exception as error:
                    return SourceStatus(endpoint=endpoint, source_name=source_name(endpoint), checked_at=timestamp(),
                                        ok=False, error=type(error).__name__), []

            requests = [asyncio.create_task(request(name)) for name in endpoints]
            successes = new_count = 0
            try:
                for completed in asyncio.as_completed(requests):
                    status, events = await completed
                    previous = self.state.sources.get(status.endpoint)
                    if not status.ok and previous:
                        status.last_success_at = previous.last_success_at
                    self.state.sources[status.endpoint] = status
                    if not status.ok:
                        continue
                    successes += 1
                    if status.endpoint == "status":
                        self.state.stats = status.meta.get("stats", self.state.stats)
                        self.state.service_status = status.meta.get("service_status", self.state.service_status)
                        self.state.pending_promises = status.meta.get("pending_promises", [])
                    for event in sorted(events, key=event_time):
                        new_count += await self.accept(event, silent)
                if successes:
                    self.state.baseline_complete = True
                self.save()
                await self.flush()
            finally:
                for task in requests:
                    task.cancel()
                await asyncio.gather(*requests, return_exceptions=True)
            return {"ok": successes > 0, "successes": successes, "endpoints": len(endpoints),
                    "new_count": new_count, "silent": silent}

    async def accept(self, event: NormalizedEvent, silent: bool = False) -> bool:
        async with self._dedup_lock:
            existing = self.state.events.get(event.dedup_key)
            if existing:
                existing.enrich(event)
                return False
            event.seen_at = event.seen_at or timestamp()
            self.state.events[event.dedup_key] = event
            if not silent and self.settings.notification.enabled:
                for target in self.state.subscriptions.values():
                    if target.enabled and event.kind in target.event_types:
                        self.state.pending_deliveries.append(dict(key=event.dedup_key, stream_id=target.stream_id,
                                                                  retries=0, next_at=0))
                self.save()
                self.kick_deliveries()
            return True

    def quiet(self, hour: int | None = None) -> bool:
        settings = self.settings.notification
        start, end = settings.quiet_start_hour, settings.quiet_end_hour
        hour = datetime.now().hour if hour is None else hour
        return start <= hour < end if start <= end else hour >= start or hour < end

    def kick_deliveries(self) -> None:
        if not self.settings.plugin.enabled or not self.settings.notification.enabled or self.quiet():
            return
        for entry in self.state.pending_deliveries:
            stream = entry["stream_id"]
            worker = self._workers.get(stream)
            if entry["next_at"] <= time.time() and (not worker or worker.done()):
                self._workers[stream] = self.spawn(self._drain(stream))

    async def _drain(self, stream: str) -> None:
        try:
            while not self.quiet() and any(entry["stream_id"] == stream and entry["next_at"] <= time.time()
                                           for entry in self.state.pending_deliveries):
                await self._deliver(stream)
        finally:
            self._workers.pop(stream, None)

    def eligible(self, entry: dict) -> bool:
        target = self.state.subscriptions.get(entry["stream_id"])
        event = self.state.events.get(entry["key"])
        return bool(target and target.enabled and event and event.kind in target.event_types)

    async def _deliver(self, stream: str) -> None:
        queue = self.state.pending_deliveries
        for entry in list(queue):
            if entry["stream_id"] != stream or entry["next_at"] > time.time() or entry not in queue:
                continue
            if self.quiet():
                return
            if not self.eligible(entry):
                queue.remove(entry)
                self.save()
                continue
            event = self.state.events[entry["key"]]
            settings = self.settings.ai_translation
            if not event.translation:
                event.translation = await self.translator.translate(event, settings)
                self.translator.tasks.pop(event.dedup_key, None)
                self.save()
            if entry not in queue or not self.eligible(entry):
                continue
            if self.quiet():
                return
            message = format_notice(event, event.translation, settings.include_original_text)
            sent = await self.send(message, stream)
            if entry not in queue:
                continue
            policy = self.settings.notification
            if sent or entry["retries"] >= policy.max_delivery_retries:
                queue.remove(entry)
                if not sent:
                    logger.warning("公告投递重试已耗尽：%s", event.dedup_key)
            else:
                entry["retries"] += 1
                entry["next_at"] = time.time() + policy.retry_backoff_seconds * entry["retries"]
            self.save()

    async def send(self, message: str, stream: str) -> bool:
        try:
            return bool(await self.ctx.send.text(message, stream))
        except Exception:
            return False

    def subscribe(self, target: Subscription) -> None:
        self.state.subscriptions[target.stream_id] = target
        self._prune()

    def unsubscribe(self, stream: str) -> None:
        if not self.state.subscriptions.pop(stream, None):
            raise ValueError("该会话尚未订阅。")
        self._prune()

    def _prune(self) -> None:
        queue = self.state.pending_deliveries
        queue[:] = [entry for entry in queue if self.eligible(entry)]
        self.save()

    def timers_for(self, target: Subscription) -> list[TimerItem]:
        return [item for item in self.state.timers.values() if item.status in ("pending", "sending")
                and (item.target.user_id, item.target.platform) == (target.user_id, target.platform)]

    def set_timer(self, target: Subscription, duration: str, label: str = "", repeat_daily: bool = False,
                  timer_id: str = "") -> TimerItem:
        if not self.settings.timer.enabled:
            raise ValueError("倒计时功能已关闭。")
        if not target.user_id or not target.stream_id:
            raise ValueError("缺少会话或用户编号。")
        old = self.state.timers.get(timer_id)
        if timer_id and (not old or old.status != "pending"):
            raise ValueError("仅支持编辑等待中的倒计时。")
        if len([item for item in self.timers_for(target) if item != old]) >= self.settings.timer.max_per_user:
            raise ValueError("已达到个人倒计时上限。")
        if old and not duration:
            due, note = old.due_at, ""
        else:
            due, note = parse_timer(duration)
        timer = TimerItem(timer_id=timer_id or uuid4().hex[:10], target=target, due_at=due, label=label or note,
                          source_text=duration or old.source_text, repeat_daily=repeat_daily,
                          created_at=old.created_at if old else int(time.time()))
        self.state.timers[timer.timer_id] = timer
        self.save()
        return timer

    def cancel_timer(self, timer_id: str, owner: Subscription | None = None) -> None:
        item = self.state.timers.get(timer_id)
        if not item or (owner and item not in self.timers_for(owner)):
            raise ValueError("找不到此倒计时。")
        if item.status == "sending":
            raise ValueError("正在发送，暂不能取消。")
        if owner:
            item.status = "cancelled"
        else:
            del self.state.timers[timer_id]
        self.save()

    async def check_timers(self, now: int | None = None) -> None:
        if not self.settings.timer.enabled:
            return
        now = int(time.time()) if now is None else now
        due = [item for item in self.state.timers.values() if item.status == "pending" and item.due_at <= now]
        if due:
            for item in due:
                item.status = "sending"
            self.save()
            try:
                await self.flush()
            except BaseException:
                for item in due:
                    item.status = "pending"
                raise
            await asyncio.gather(*(self._fire(item, now) for item in due))
            await self.flush()

    async def _fire(self, item: TimerItem, now: int) -> None:
        try:
            sent = await self.remind(item)
            item.status = "sent" if sent else "failed"
            item.last_error = "" if sent else "提醒投递失败"
            if item.repeat_daily:
                item.due_at += ((now - item.due_at) // 86400 + 1) * 86400
                item.status = "pending"
        finally:
            if item.status == "sending":
                item.status = "pending"
            self.save()

    async def remind(self, timer: TimerItem) -> bool:
        target = timer.target
        text = f"额度倒计时已结束：{timer.label or '请检查额度'}。请查看 Settings → Usage 或 /usage。"
        group = target.group_id or target.chat_type == "group"
        if group and self.settings.timer.prefer_private_delivery:
            try:
                private = stream_id_of(await self.ctx.chat.get_stream_by_user_id(target.user_id, target.platform))
            except Exception:
                private = ""
            if not private:
                try:
                    private = stream_id_of(await self.ctx.chat.open_session(platform=target.platform, chat_type="private",
                                                                           user_id=target.user_id))
                except Exception:
                    private = ""
            if private and await self.send(text, private):
                return True
        if group and self.settings.timer.mention_in_group:
            try:
                await self.ctx.send.custom("at", target.user_id, target.stream_id)
            except Exception:
                logger.warning("群内提及失败，继续发送文字提醒")
        return await self.send(text, target.stream_id)

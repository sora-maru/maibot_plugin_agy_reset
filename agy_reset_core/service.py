from __future__ import annotations

import asyncio
import logging
import math
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from uuid import uuid4

import aiohttp
from maibot_sdk import PluginContext

from .models import TYPES, NormalizedEvent, PendingDelivery, PluginState, SourceStatus, Subscription, TimerItem, timestamp
from .sources import event_time, fetch, source_name
from .storage import StateStore
from .timer_parser import parse_timer
from .translator import Translator, format_notice


logger = logging.getLogger(__name__)


def delivery_succeeded(result: bool | dict) -> bool:
    return result.get("sent") is True if isinstance(result, dict) else result is True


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
        self._generation = 0
        self._closing = False
        self._closed = False
        self._lifecycle = asyncio.Lock()
        self._inflight: set[asyncio.Task] = set()
        self._seq = 0
        self.state.seen_keys = list(dict.fromkeys([*self.state.seen_keys, *self.state.events]))[-2000:]
        self._trim()
        self._round_lock = asyncio.Lock()
        self._chat_refresh_lock = asyncio.Lock()
        self._last_chat_refresh: float | None = None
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
            self._seq += 1
            self.store.save(self.state, self._seq)
            return
        self._dirty = True
        if self._writer is None or self._writer.done():
            self._writer = loop.create_task(self._write_snapshots())
            self._writer.add_done_callback(self._finished)

    async def _write_snapshots(self) -> None:
        while self._dirty:
            self._dirty = False
            self._seq += 1
            try:
                snapshot = self.state.model_copy(deep=True)
                await asyncio.to_thread(self.store.save, snapshot, self._seq)
            except (Exception, asyncio.CancelledError):
                self._dirty = True
                raise

    async def flush(self) -> None:
        if self._dirty and (not self._writer or self._writer.done()):
            self.save()
        if self._writer:
            await asyncio.shield(self._writer)

    @property
    def active(self) -> bool:
        return not self._closing and not self._closed and self.settings.plugin.enabled

    @contextmanager
    def operation(self):
        if not self.active:
            raise ValueError("插件已关闭")
        task = asyncio.current_task()
        nested = task in self._inflight
        self._inflight.add(task)
        try:
            yield self._generation
        finally:
            if not nested:
                self._inflight.discard(task)

    def spawn(self, coroutine) -> asyncio.Task:
        if not self.active:
            coroutine.close()
            raise ValueError("插件已关闭")
        task = asyncio.create_task(coroutine)
        self.tasks.add(task)
        task.add_done_callback(self._finished)
        return task

    def _finished(self, task: asyncio.Task) -> None:
        self.tasks.discard(task)
        if not task.cancelled() and task.exception():
            logger.error("额度提醒后台任务异常", exc_info=task.exception())

    def start(self) -> None:
        if self.settings.plugin.enabled and not self._closing and self.session is None:
            self._closed = False
            self.session = aiohttp.ClientSession()
            self.spawn(self._loop(True))
            self.spawn(self._loop(False))

    async def _loop(self, monitor: bool) -> None:
        generation = self._generation
        while self.active and generation == self._generation:
            try:
                if monitor:
                    await self.poll_once()
                else:
                    try:
                        self.kick_deliveries()
                    except Exception:
                        logger.exception("公告队列调度失败")
                    await self.check_timers()
            except Exception:
                logger.exception("监控或提醒检查失败")
            if not self.active:
                return
            await asyncio.sleep(self.settings.monitor.interval_seconds if monitor else self.settings.timer.check_interval_seconds)

    async def reload(self, settings) -> None:
        async with self._lifecycle:
            await self._stop()
            self.settings = settings
            self.start()

    async def close(self) -> None:
        async with self._lifecycle:
            await self._stop()

    async def _stop(self) -> None:
        self._closing = True
        self._generation += 1
        try:
            while pending := (self.tasks | self._inflight) - {asyncio.current_task()}:
                for task in pending:
                    if not task.done() and not task.cancelling():
                        task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
                self.tasks.difference_update(pending)
                self._inflight.difference_update(pending)
            self.web_jobs.clear()
            self._workers.clear()
            await self.translator.close()
            if self.session is not None:
                await self.session.close()
                self.session = None
            for item in self.state.timers.values():
                if item.status == "sending":
                    item.status = "pending"
            if self._writer and not self._writer.done():
                self._writer.cancel()
                await asyncio.gather(self._writer, return_exceptions=True)
            self.save()
            await self.flush()
        finally:
            self._closed = True
            self._closing = False

    async def refresh_from_chat(self, user_id: str) -> dict:
        async with self._chat_refresh_lock:
            rules = self.settings.commands
            if not user_id or user_id not in rules.admin_ids:
                raise ValueError("无权手动刷新。请在配置中填写管理员名单，或通过 WebUI 刷新。")
            now = time.monotonic()
            if self._last_chat_refresh is not None:
                remaining = rules.refresh_cooldown_seconds - (now - self._last_chat_refresh)
                if remaining > 0:
                    raise ValueError(f"手动刷新冷却中，请等待 {math.ceil(remaining)} 秒后重试。")
            self._last_chat_refresh = now
        return await self.poll_once()

    async def poll_once(self, session: aiohttp.ClientSession | None = None) -> dict:
        with self.operation() as generation:
            return await self._poll(session, generation)

    async def _poll(self, session, generation: int) -> dict:
        async with self._round_lock:
            if not self.active or generation != self._generation:
                raise asyncio.CancelledError
            monitor = self.settings.monitor
            endpoints = ["status", "resets"] if monitor.geminireset_enabled else []
            if monitor.antigravityreset_enabled:
                endpoints.append("monitor")
            silent_count = 0
            silent_claimed_keys: set[str] = set()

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
                    if not self.active or generation != self._generation:
                        raise asyncio.CancelledError
                    previous = self.state.sources.get(status.endpoint)
                    if not status.ok and previous:
                        status.last_success_at = previous.last_success_at
                    self.state.sources[status.endpoint] = status
                    if not status.ok:
                        continue
                    successes += 1
                    first = status.endpoint not in self.state.baselined_endpoints
                    silent = first and monitor.silent_baseline_on_first_run
                    silent_count += int(silent)
                    if status.endpoint == "status":
                        self.state.stats = status.meta.get("stats", self.state.stats)
                        self.state.service_status = status.meta.get("service_status", self.state.service_status)
                        self.state.pending_promises = status.meta.get("pending_promises", [])
                    for event in sorted(events, key=event_time):
                        new_count += await self.accept(event, silent, silent_claimed_keys)
                    if first:
                        self.state.baselined_endpoints.append(status.endpoint)
                if successes:
                    self.state.baseline_complete = True
                    self._trim()
                self.save()
                await self.flush()
            finally:
                for task in requests:
                    task.cancel()
                await asyncio.gather(*requests, return_exceptions=True)
            return {"ok": successes > 0, "successes": successes, "endpoints": len(endpoints),
                    "new_count": new_count, "silent": bool(successes and silent_count == successes), "silent_count": silent_count}

    async def accept(self, event: NormalizedEvent, silent: bool = False,
                     silent_claimed_keys: set[str] | None = None) -> bool:
        if not self.active:
            return False
        with self.operation() as generation:
            async with self._dedup_lock:
                if not self.active or generation != self._generation:
                    return False
                key = event.dedup_key
                existing = self._event(key)
                promote = not silent and silent_claimed_keys is not None and key in silent_claimed_keys
                if promote:
                    silent_claimed_keys.remove(key)
                    if existing:
                        event.enrich(existing)
                        event.seen_at = existing.seen_at
                        self.state.queued_events.pop(key, None)
                else:
                    if existing:
                        existing.enrich(event)
                        return False
                    if key in self.state.seen_keys:
                        return False
                    if silent and silent_claimed_keys is not None:
                        silent_claimed_keys.add(key)
                    self.state.seen_keys.append(key)
                    del self.state.seen_keys[:-2000]
                event.seen_at = event.seen_at or timestamp()
                self.state.events[key] = event
                if not silent and self.settings.notification.enabled:
                    for target in self.state.subscriptions.values():
                        if target.enabled and event.kind in target.event_types:
                            self.state.pending_deliveries.append(PendingDelivery(key=key, stream_id=target.stream_id))
                    self.kick_deliveries()
                self._trim()
                if not silent:
                    self.save()
                return not promote

    def _event(self, key: str) -> NormalizedEvent | None:
        return self.state.events.get(key) or self.state.queued_events.get(key)

    def _trim(self) -> None:
        state = self.state
        reserved = {entry.key for entry in state.pending_deliveries} | set(state.pending_promises)
        for key in list(state.queued_events):
            if key not in reserved:
                del state.queued_events[key]
        if len(state.events) > 100:
            ordered = sorted(state.events.values(), key=lambda item: (event_time(item), item.seen_at))
            for item in ordered[:-100]:
                if item.dedup_key in reserved:
                    state.queued_events[item.dedup_key] = item
                del state.events[item.dedup_key]
        terminal = [item for item in state.timers.values() if item.status not in ("pending", "sending")]
        for item in sorted(terminal, key=lambda item: item.due_at)[:-100]:
            del state.timers[item.timer_id]

    def quiet(self, hour: int | None = None) -> bool:
        settings = self.settings.notification
        start, end = settings.quiet_start_hour, settings.quiet_end_hour
        hour = datetime.now().hour if hour is None else hour
        return start <= hour < end if start <= end else hour >= start or hour < end

    def kick_deliveries(self) -> None:
        if not self.active or not self.settings.notification.enabled or self.quiet():
            return
        for entry in self.state.pending_deliveries:
            stream = entry.stream_id
            worker = self._workers.get(stream)
            if entry.next_at <= time.time() and (not worker or worker.done()):
                self._workers[stream] = self.spawn(self._drain(stream))

    def eligible(self, entry: PendingDelivery) -> bool:
        target = self.state.subscriptions.get(entry.stream_id)
        event = self._event(entry.key)
        return bool(target and target.enabled and event and event.kind in target.event_types)

    async def _drain(self, stream: str) -> None:
        generation = self._generation
        queue = self.state.pending_deliveries
        try:
            while self.active and generation == self._generation and not self.quiet():
                entry = next((item for item in queue if item.stream_id == stream and item.next_at <= time.time()), None)
                if entry is None:
                    return
                try:
                    sent = await self._deliver(entry)
                except Exception:
                    logger.exception("公告处理异常：%s", entry.key)
                    sent = False
                if sent is None or not self.active or generation != self._generation:
                    return
                if entry not in queue:
                    continue
                policy = self.settings.notification
                if sent or entry.retries >= policy.max_delivery_retries:
                    queue.remove(entry)
                    if not sent:
                        logger.warning("公告投递重试已耗尽：%s", entry.key)
                    self._trim()
                else:
                    entry.retries += 1
                    entry.next_at = time.time() + policy.retry_backoff_seconds * entry.retries
                self.save()
        finally:
            self._workers.pop(stream, None)

    async def _deliver(self, entry: PendingDelivery) -> bool | None:
        if not self.eligible(entry):
            return True
        event = self._event(entry.key)
        settings = self.settings.ai_translation
        if not event.translation:
            event.translation = await self.translator.translate(event, settings)
            self.save()
        if not self.active or self.quiet():
            return None
        if entry not in self.state.pending_deliveries or not self.eligible(entry):
            return True
        message = format_notice(event, event.translation, settings.include_original_text)
        return await self.send(message, entry.stream_id)

    async def send(self, message: str, stream: str) -> bool:
        if not self.active:
            return False
        try:
            return delivery_succeeded(await self.ctx.send.text(message, stream))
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
        self._trim()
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
        self._trim()
        self.save()

    async def check_timers(self, now: int | None = None) -> None:
        if not self.active or not self.settings.timer.enabled:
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
            self._trim()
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
                    private = stream_id_of(await self.ctx.chat.open_session(platform=target.platform,
                                                                           user_id=target.user_id))
                except Exception:
                    private = ""
            if private and await self.send(text, private):
                return True
        if group and self.settings.timer.mention_in_group:
            try:
                mention = await self.ctx.send.custom("at", target.user_id, target.stream_id)
                if not delivery_succeeded(mention):
                    logger.warning("群内提及失败，继续发送文字提醒")
            except Exception:
                logger.warning("群内提及失败，继续发送文字提醒")
        return await self.send(text, target.stream_id)

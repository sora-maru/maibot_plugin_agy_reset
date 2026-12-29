import asyncio
import importlib.util
import sys
import threading
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from maibot_sdk import CONFIG_RELOAD_SCOPE_SELF

from agy_reset_core import service, translator
from agy_reset_core.models import NormalizedEvent, SourceStatus, Subscription
from agy_reset_core.translator import FALLBACK


def load_module(monkeypatch, name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)
    spec.loader.exec_module(module)
    return module


def test_host_registry_cancelled_writer_cannot_overwrite(plugin, monkeypatch):
    root = Path(__file__).resolve().parents[3] / "work/pa-host-1.5.0/src/plugin_runtime"
    if not root.is_dir():
        pytest.skip("需要本地 Host 1.5.0 源码")
    load_module(monkeypatch, "src.plugin_runtime.protocol.errors", root / "protocol/errors.py")
    registry = load_module(monkeypatch, "agy_host_registry", root / "runner/task_registry.py").PluginTaskRegistry()

    async def check():
        runner = plugin.service
        store = runner.store
        original = store.save
        entered = asyncio.Event()
        ended = asyncio.Event()
        gate = threading.Event()
        loop = asyncio.get_running_loop()

        def delayed(snapshot, seq):
            if seq == 1:
                loop.call_soon_threadsafe(entered.set)
                assert gate.wait(5)
            original(snapshot, seq)
            if seq == 1:
                loop.call_soon_threadsafe(ended.set)

        monkeypatch.setattr(store, "save", delayed)
        registry.activate("agy")
        with registry.task_factory():
            try:
                with registry.scope("agy"):
                    runner.subscribe(Subscription(stream_id="old"))
                    await asyncio.wait_for(entered.wait(), 2)
                await registry.cancel_and_wait("agy")
                assert runner._writer.cancelled()
                runner.state.subscriptions.clear()
                runner.state.stats = {"resets": 42}
                with registry.scope("agy", cleanup=True):
                    await asyncio.wait_for(runner.close(), 2)
                assert store.last_written_seq == 2
            finally:
                gate.set()
            await asyncio.wait_for(ended.wait(), 2)
            await registry.cancel_and_wait("agy")
        assert store.load() == runner.state and not store.load().subscriptions

    asyncio.run(check())


@pytest.mark.parametrize("disable", [False, True])
def test_manual_poll_is_drained(plugin, event, monkeypatch, disable):
    async def check():
        runner = plugin.service
        runner.settings.monitor.silent_baseline_on_first_run = False
        runner.subscribe(Subscription(stream_id="room"))
        started = asyncio.Event()
        cleanup = asyncio.Event()
        requests = []

        async def fetch(session, endpoint, settings):
            requests.append(asyncio.current_task())
            started.set()
            try:
                await asyncio.sleep(20)
            except asyncio.CancelledError:
                await cleanup.wait()
                return SourceStatus(endpoint=endpoint, ok=True), [event]

        monkeypatch.setattr(service, "fetch", fetch)
        manual = asyncio.create_task(plugin.handle_agy("room", args="check"))
        await asyncio.wait_for(started.wait(), 2)
        if disable:
            updated = plugin.get_default_config()
            updated["plugin"]["enabled"] = False
            plugin.set_plugin_config(updated)
            closing = asyncio.create_task(plugin.on_config_update(CONFIG_RELOAD_SCOPE_SELF, updated, "2"))
        else:
            closing = asyncio.create_task(runner.close())
        await asyncio.sleep(0)
        assert runner._closing and manual in runner._inflight
        assert not await runner.accept(event)
        with pytest.raises(ValueError):
            runner.spawn(asyncio.sleep(0))
        with pytest.raises(ValueError):
            await runner.poll_once()
        cleanup.set()
        await asyncio.wait_for(closing, 2)
        assert manual.cancelled() and all(task.done() for task in requests)
        assert runner._closed and not runner.tasks and not runner._inflight and not runner._workers
        assert not runner.state.events and not runner.state.pending_deliveries
        runner.kick_deliveries()
        assert not await runner.accept(event)
        assert not plugin.ctx.send.text.called

    asyncio.run(check())


def test_endpoint_warmup_after_partial_failure(plugin, monkeypatch):
    async def check():
        runner = plugin.service
        runner.subscribe(Subscription(stream_id="demo"))
        available = {}

        async def fetch(session, endpoint, settings):
            if endpoint not in available:
                raise TimeoutError
            return SourceStatus(endpoint=endpoint, ok=True), [
                NormalizedEvent(dedup_key=key, kind="reset", text=key) for key in available[endpoint]]

        monkeypatch.setattr(service, "fetch", fetch)
        await runner.poll_once()
        assert not runner.state.baselined_endpoints and not runner.state.baseline_complete
        available["monitor"] = ["old-backup"]
        await runner.poll_once()
        assert runner.state.baselined_endpoints == ["monitor"] and runner.state.baseline_complete
        available.update(status=["old-main"], resets=["old-main", "history"])
        await runner.poll_once()
        assert set(runner.store.load().baselined_endpoints) == set(available)
        assert len(runner.state.events) == 3 and not plugin.ctx.send.text.called
        available["resets"].append("new")
        await runner.poll_once()
        await asyncio.gather(*runner.tasks)
        plugin.ctx.send.text.assert_awaited_once()
        assert "new" in plugin.ctx.send.text.call_args.args[0]
        await runner.close()

    asyncio.run(check())


def test_extreme_time_and_format_fallback(plugin, event, monkeypatch):
    async def check():
        runner = plugin.service
        runner.subscribe(Subscription(stream_id="demo"))
        plugin.ctx.llm.generate.side_effect = RuntimeError
        event.at = "9999-12-31T18:00:00Z"
        await runner.accept(event)
        await asyncio.gather(*runner.tasks)
        message = plugin.ctx.send.text.call_args.args[0]
        assert plugin.ctx.llm.generate.await_count == 2
        assert all(text in message for text in (event.at, event.text, FALLBACK, event.url, "Gemini", "Pro"))
        assert not runner.state.pending_deliveries
        monkeypatch.setattr(translator, "display_time", lambda _: 1 / 0)
        assert event.text in translator.format_notice(event, event.translation, True)
        await runner.close()

    asyncio.run(check())


def test_cancelled_generation_can_retry(plugin, event):
    async def check():
        runner = plugin.service
        runner.subscribe(Subscription(stream_id="demo"))
        plugin.ctx.llm.generate.side_effect = [asyncio.CancelledError(), {"success": True, "response": "成功重置"}]
        await runner.accept(event)
        results = await asyncio.gather(*runner.tasks, return_exceptions=True)
        assert isinstance(results[0], asyncio.CancelledError)
        assert not runner.translator.tasks and len(runner.state.pending_deliveries) == 1
        runner.kick_deliveries()
        await asyncio.gather(*runner.tasks)
        assert not runner.translator.tasks and not runner.state.pending_deliveries
        assert plugin.ctx.llm.generate.await_count == 2
        assert "成功重置" in plugin.ctx.send.text.call_args.args[0]
        await runner.close()

    asyncio.run(check())


def test_queue_entry_failure_isolated(plugin, event, monkeypatch):
    async def check():
        runner = plugin.service
        runner.subscribe(Subscription(stream_id="demo"))
        deliver = AsyncMock(side_effect=[RuntimeError(), True])
        monkeypatch.setattr(runner, "_deliver", deliver)
        await runner.accept(event)
        await runner.accept(event.model_copy(update={"dedup_key": "second"}))
        await asyncio.gather(*runner.tasks)
        entry, = runner.state.pending_deliveries
        assert entry.key == event.dedup_key and entry.retries == 1 and entry.next_at > 0
        assert deliver.await_count == 2
        await runner.close()

    asyncio.run(check())

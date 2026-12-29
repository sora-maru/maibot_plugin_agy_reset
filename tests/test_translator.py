import asyncio
import threading
import time

import pytest

from agy_reset_core.models import Subscription
from agy_reset_core.translator import FALLBACK, format_notice


SUCCESS = {"success": True, "response": " 额度已重置。 ", "model": "actual"}


def test_single_flight_custom_model(plugin, event):
    async def check():
        translator = plugin.service.translator
        settings = plugin.config.ai_translation
        settings.model_name = "specific"
        results = await asyncio.gather(*(translator.translate(event, settings) for _ in range(10)))
        assert all(result == results[0] for result in results)
        assert await translator.translate(event, settings) == results[0]
        plugin.ctx.llm.generate.assert_awaited_once()
        assert plugin.ctx.llm.generate.call_args.kwargs == {"model_name": "specific"}
        assert translator.status["total_success"] == translator.status["total_attempts"] == 1
        assert event.text not in format_notice(event, results[0], False)
        assert event.text in format_notice(event, results[0], True)

    asyncio.run(check())


@pytest.mark.parametrize("failure", [TimeoutError(), RuntimeError(), None, "bad", {"success": False},
                                     {"success": True, "response": "  "}, {"success": True, "response": 123}])
def test_second_success(plugin, event, failure):
    plugin.ctx.llm.generate.side_effect = [failure, SUCCESS]
    translator = plugin.service.translator
    result = asyncio.run(translator.translate(event, plugin.config.ai_translation))
    assert result.attempts == 2 and not result.degraded and result.text == "额度已重置。"
    assert result.model == "actual" and result.generated_at and not result.error
    assert plugin.ctx.llm.generate.call_args.kwargs == {"task_name": "utils"}
    assert translator.status["consecutive_failures"] == translator.status["total_fallbacks"] == 0
    assert translator.status["total_success"] == 1 and translator.status["total_attempts"] == 2


@pytest.mark.parametrize("mode", ["timeout", "exception", "empty", "invalid", "failed"])
def test_two_failures_deliver_to_everyone(plugin, event, mode):
    async def slow(*args, **kwargs):
        await asyncio.sleep(5)

    async def check():
        runner = plugin.service
        for stream in ("group", "private"):
            runner.subscribe(Subscription(stream_id=stream, chat_type=stream))
        generate = plugin.ctx.llm.generate
        if mode == "timeout":
            runner.settings.ai_translation = runner.settings.ai_translation.model_copy(update={"timeout_seconds": 0.05})
            generate.side_effect = slow
        elif mode == "exception":
            generate.side_effect = RuntimeError("offline")
        else:
            generate.return_value = {"success": mode != "failed", "response": "" if mode == "empty" else "invalid"}
        await runner.flush()
        start = time.monotonic()
        await runner.accept(event)
        await asyncio.wait_for(asyncio.gather(*runner.tasks), timeout=1.5)
        elapsed = time.monotonic() - start
        assert elapsed < 1.5 and (mode != "timeout" or elapsed >= 0.09)
        assert generate.await_count == 2 and event.translation.attempts == 2 and event.translation.degraded
        assert event.translation.error and event.translation.text == event.text
        stats = runner.state.translator_status
        assert stats["total_attempts"] == stats["consecutive_failures"] == 2
        assert stats["total_fallbacks"] == 1 and not stats["total_success"] and stats["last_error"]
        assert not runner.state.pending_deliveries
        calls = plugin.ctx.send.text.await_args_list
        assert len(calls) == 2 and {call.args[1] for call in calls} == {"group", "private"}
        for call in calls:
            for part in (FALLBACK, event.text, event.url, "Gemini", "Pro", "额度重置", "02:30", "18:30 UTC"):
                assert part in call.args[0]
        await runner.close()
        assert not runner.store.load().pending_deliveries

    asyncio.run(check())


def test_disabled(plugin, event):
    plugin.config.ai_translation.enabled = False
    result = asyncio.run(plugin.service.translator.translate(event, plugin.config.ai_translation))
    assert not result.degraded and not result.attempts and not plugin.ctx.llm.generate.called
    assert "已关闭翻译" in format_notice(event, result, True)


def test_slow_storage_does_not_delay_fallback(plugin, event, monkeypatch):
    async def check():
        runner = plugin.service
        blocked = threading.Event()
        started = asyncio.Event()
        loop = asyncio.get_running_loop()
        save = runner.store.save

        def slow_write(snapshot, seq):
            loop.call_soon_threadsafe(started.set)
            if not blocked.wait(timeout=4):
                raise TimeoutError("storage stalled")
            save(snapshot, seq)

        monkeypatch.setattr(runner.store, "save", slow_write)
        plugin.ctx.llm.generate.side_effect = RuntimeError
        runner.subscribe(Subscription(stream_id="demo"))
        try:
            await asyncio.wait_for(started.wait(), timeout=2)
            await runner.accept(event)
            await asyncio.wait_for(asyncio.gather(*runner.tasks), timeout=1)
            assert FALLBACK in plugin.ctx.send.text.call_args.args[0]
        finally:
            blocked.set()
            await runner.close()
        assert runner.store.load().events[event.dedup_key].translation.degraded

    asyncio.run(check())

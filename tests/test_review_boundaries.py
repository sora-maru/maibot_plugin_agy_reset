import asyncio
import json
from datetime import datetime
from unittest.mock import AsyncMock, Mock

import pytest

from agy_reset_core import webui_api
from agy_reset_core.commands import report_text
from agy_reset_core.models import PendingDelivery, PluginState, Subscription, TimerItem
from agy_reset_core.sources import parse
from agy_reset_core.timer_parser import parse_timer
from agy_reset_core.translator import BEIJING


@pytest.mark.parametrize("endpoint,key", [("monitor", "events"), ("resets", "data")])
def test_bad_records_are_skipped(endpoint, key):
    meta = {}
    items = [{"kind": "reset", "id": "only-id"}, {"kind": "reset", "text": ["wrong"]},
             {"kind": "reset", "text": "ok"}, {"kind": "reset", "models": 3, "text": "wrong"}, None]
    event, = parse(endpoint, json.dumps({key: items}).encode(), meta)
    assert event.text == "ok" and meta["skipped_records"] == 4
    payload = {"last_reset": {"id": "bad"}, "pending_promises": [{"title": "soon"}, 42],
               "service_status": {"active_incidents": [None, "outage"]}}
    records = parse("status", json.dumps(payload).encode(), meta)
    assert [item.kind for item in records] == ["promise", "incident"] and meta["skipped_records"] == 3


def test_invalid_queue_and_deduplication():
    valid = {"key": "x:1", "stream_id": "room", "next_at": 0}
    entries = [None, {}, valid, {**valid, "retries": -1}, {**valid, "next_at": "bad"}, valid, {**valid, "key": " "}]
    state = PluginState.model_validate_json(json.dumps({"pending_deliveries": entries}))
    assert state.pending_deliveries == [PendingDelivery(**valid)]
    assert not PluginState.model_validate({"pending_deliveries": "corrupt"}).pending_deliveries


def test_timer_check_independent_of_queue(plugin, monkeypatch):
    async def check():
        runner = plugin.service
        called = asyncio.Event()
        monkeypatch.setattr(runner, "kick_deliveries", Mock(side_effect=RuntimeError))
        monkeypatch.setattr(runner, "check_timers", AsyncMock(side_effect=called.set))
        runner.spawn(runner._loop(False))
        await asyncio.wait_for(called.wait(), 1)
        await runner.close()

    asyncio.run(check())


def test_management_awaits_write_and_retries_failure(plugin, monkeypatch):
    async def check():
        runner = plugin.service
        store = runner.store
        original = store.save
        monkeypatch.setattr(store, "save", Mock(side_effect=OSError("disk")))
        with pytest.raises(OSError):
            await plugin.web_subscribe("room")
        assert runner._dirty
        monkeypatch.setattr(store, "save", original)
        await runner.flush()
        assert store.load().subscriptions["room"].enabled
        await plugin.web_subscribe("room", enabled=False)
        assert not store.load().subscriptions["room"].enabled
        await plugin.web_unsubscribe("room")
        assert not store.load().subscriptions
        await plugin.handle_agy_sub("room", args="reset")
        assert store.load().subscriptions["room"].event_types == ["reset"]
        await plugin.handle_agy_unsub("room")
        assert not store.load().subscriptions
        created = await plugin.web_add_timer("room", "u", "1h")
        key = created["timer_id"]
        assert store.load().timers[key].status == "pending"
        await plugin.web_edit_timer(key, "room", "u", label="更新")
        assert store.load().timers[key].label == "更新"
        await plugin.web_cancel_timer(key)
        assert not store.load().timers
        await plugin.handle_agy_timer("room", args="2h", user_id="u")
        key, = store.load().timers
        await plugin.handle_agy_timer("room", args="del " + key, user_id="u")
        assert store.load().timers[key].status == "cancelled"
        await runner.close()

    asyncio.run(check())


@pytest.mark.parametrize("text,expected", [
    ("1 hour and 30 minutes", "01 13:30"), ("1 hour, 30 minutes", "01 13:30"),
    ("2027-01-02T04:30:00Z", "02 12:30"), ("Reset at 18:30 UTC", "02 02:30"),
    ("2027-01-02T06:30:00+02:00", "02 12:30"), ("04:00Z", "02 12:00"),
])
def test_timer_zones(text, expected):
    now = datetime(2027, 1, 1, 12, tzinfo=BEIJING)
    seconds, label = parse_timer(text, int(now.timestamp()))
    assert datetime.fromtimestamp(seconds, BEIJING).strftime("%d %H:%M") == expected
    assert not label


@pytest.mark.parametrize("text", ["1h 18:30", "18:30 1h", "18:00 19:00", "18:30 PST", "18:30 XYZ", "18:30+25:00"])
def test_timer_conflicts(text):
    with pytest.raises(ValueError, match="冲突|时区"):
        parse_timer(text)


def test_bounded_state_and_web_payload(plugin, event, monkeypatch):
    async def check():
        runner = plugin.service
        target = Subscription(stream_id="demo")
        runner.subscribe(target)
        monkeypatch.setattr(runner, "quiet", lambda: True)
        await runner.accept(event)
        for index in range(2005):
            item = event.model_copy(update={"dedup_key": str(index), "at": "2027-01-01", "text": "计" * 3000})
            await runner.accept(item, True)
        assert len(runner.state.seen_keys) == 2000 and len(runner.state.events) == 100
        assert not await runner.accept(event.model_copy(update={"dedup_key": "1500"}))
        assert event.dedup_key in runner.state.queued_events
        for index in range(120):
            runner.state.timers[str(index)] = TimerItem(timer_id=str(index), due_at=index, status="sent", target=target)
        runner._trim()
        assert len(runner.state.timers) == 100 and "119" in runner.state.timers
        runner.state.service_status = {"active_incidents": ["警" * 90000] * 20}
        assert len(json.dumps(await plugin.web_status())) < 256 * 1024
        offset = 0
        count = 0
        while offset is not None:
            data = await plugin.web_events(offset)
            assert len(json.dumps(data)) < 160 * 1024
            count += len(data["items"])
            offset = data["next_offset"]
        assert count == 100
        monkeypatch.setattr(runner, "quiet", lambda: False)
        runner.kick_deliveries()
        await asyncio.gather(*runner.tasks)
        plugin.ctx.send.text.assert_awaited_once()
        assert not runner.state.queued_events
        await runner.close()

    asyncio.run(check())


def test_job_ids_are_independent_and_expire(plugin, monkeypatch):
    async def check():
        monkeypatch.setattr(webui_api, "JOB_WAIT", 0)
        release = asyncio.Event()

        async def result(value):
            await release.wait()
            return {"text": value}

        first = await plugin.web.run_job(lambda: result("first"))
        second = await plugin.web.run_job(lambda: result("second"))
        assert first["pending"] and first["job_id"] != second["job_id"]
        release.set()
        await asyncio.gather(*plugin.service.tasks)
        jobs = (await plugin.web_status())["jobs"]
        assert jobs[first["job_id"]]["text"] == "first" and jobs[second["job_id"]]["text"] == "second"
        plugin.service.web_jobs[first["job_id"]]["expires"] = 0
        assert first["job_id"] not in (await plugin.web_status())["jobs"]
        monkeypatch.setattr(webui_api, "JOB_TIMEOUT", 0.01)
        deadline = await plugin.web.run_job(lambda: asyncio.sleep(1))
        await asyncio.gather(*plugin.service.tasks)
        assert "超时" in (await plugin.web_status())["jobs"][deadline["job_id"]]["message"]
        await plugin.service.close()

    asyncio.run(check())


@pytest.mark.parametrize("total,success,label", [(0, 0, "无启用监控源"), (3, 0, "全部失败"), (3, 1, "部分成功"), (3, 3, "全部成功")])
def test_poll_outcomes(plugin, total, success, label):
    async def check():
        report = dict(ok=bool(success), successes=success, endpoints=total, new_count=0)
        plugin.service.poll_once = AsyncMock(return_value=report)
        assert label in report_text(report)
        assert label in (await plugin.handle_agy("room", args="check"))[1]
        assert label in (await plugin.web_refresh())["summary"]

    asyncio.run(check())


def test_webui_validation(plugin):
    async def check():
        for value in (None, ["reset"], 42, "reset" + " " * 100):
            with pytest.raises(ValueError):
                await plugin.web_subscribe("room", event_types=value)
        with pytest.raises(ValueError):
            await plugin.web_streams("invalid", group_id="42")
        assert not plugin.service.state.subscriptions

    asyncio.run(check())

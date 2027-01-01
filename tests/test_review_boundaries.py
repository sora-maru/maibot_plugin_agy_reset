import asyncio
import importlib.util
import json
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from agy_reset_core import webui_api
from agy_reset_core.commands import report_text, timer_line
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
        await plugin.handle_agy_sub("room", text="/agy_sub", args="reset")
        assert store.load().subscriptions["room"].event_types == ["reset"]
        await plugin.handle_agy_unsub("room", text="/agy_unsub")
        assert not store.load().subscriptions
        created = await plugin.web_add_timer("room", "u", "1h")
        key = created["timer_id"]
        assert store.load().timers[key].status == "pending"
        await plugin.web_edit_timer(key, "room", "u", label="更新")
        assert store.load().timers[key].label == "更新"
        await plugin.web_cancel_timer(key)
        assert not store.load().timers
        await plugin.handle_agy_timer("room", text="/agy_timer", args="2h", user_id="u")
        key, = store.load().timers
        await plugin.handle_agy_timer("room", text="/agy_timer", args="del " + key, user_id="u")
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
        plugin.config.commands.admin_ids = ["admin"]
        assert label in (await plugin.handle_agy("room", text="/agy", args="check", user_id="admin"))[1]
        assert label in (await plugin.web_refresh())["summary"]

    asyncio.run(check())


def test_incident_sanitization_and_legacy_health(plugin):
    meta = {}
    payload = {"last_reset": None, "service_status": {
        "ok": [], "active_incidents": [None, 123, "outage", {"title": "slow", "extra": [1]}, {"text": []}],
    }}
    records = parse("status", json.dumps(payload).encode(), meta)
    assert [record.text for record in records] == ["outage", "slow"]
    assert meta["service_status"]["active_incidents"] == ["outage", "slow"]
    assert meta["service_status"]["ok"] is None and meta["skipped_records"] == 3
    plugin.service.state.service_status = payload["service_status"]
    assert "Google AI 服务：未知" in asyncio.run(plugin.handle_agy("room", text="/agy"))[1]


def test_host_150_json_limits(plugin):
    path = Path(__file__).resolve().parents[3] / "work/agy-reset-host-1.5.1/src/plugin_runtime/webui_schema.py"
    if not path.is_file():
        pytest.skip("需要本地 Host 1.5.1 源码")
    spec = importlib.util.spec_from_file_location("agy_host_webui_schema", path)
    host = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(host)
    nested = "deep"
    for _ in range(30):
        nested = {"child": nested}
    large = {"nested": nested, "long": "文" * 5000, "values": [[0] * 150 for _ in range(200)]}
    with pytest.raises(ValueError):
        host.validate_json(large, max_bytes=512 * 1024)
    meta = {}
    parse("status", json.dumps({"last_reset": None, "stats": large, "monitor": large}).encode(), meta)
    host.validate_json(meta, max_depth=6, max_bytes=512 * 1024)
    assert len(meta["stats"]["long"]) == 2048 and len(meta["stats"]["values"][0]) <= 100
    state = plugin.service.state
    state.stats = large
    state.service_status = {"ok": True, "extra": large}
    record, = parse("monitor", json.dumps({"events": [{"kind": "reset", "text": "new", "verification": large}]}).encode())
    host.validate_json(record.verification, max_depth=6, max_bytes=512 * 1024)
    for index in range(15):
        state.events[str(index)] = record.model_copy(update={"dedup_key": str(index)})
    host.validate_json(asyncio.run(plugin.web_status()), max_bytes=512 * 1024)
    offset = 0
    total = 0
    while offset is not None:
        response = asyncio.run(plugin.web_events(offset))
        assert response["items"] and webui_api.node_count(response) <= 8000
        host.validate_json(response, max_bytes=512 * 1024)
        total += len(response["items"])
        offset = response["next_offset"]
    assert total == len(state.events)


def test_timer_limits_and_parenthesized_zone():
    now = int(datetime(2027, 1, 1, 12, tzinfo=BEIJING).timestamp())
    assert parse_timer("18:30 (UTC) 备注", now) == parse_timer("18:30 UTC 备注", now)
    for value in ("18:30 (PST)", "18:30 (EST)", "9999-01-01 12:30", "4000d"):
        with pytest.raises(ValueError, match="时区|范围"):
            parse_timer(value, now)
    item = TimerItem(timer_id="old", target=Subscription(stream_id="demo"), due_at=10 ** 30)
    assert "到期时间无效" in timer_line(item)


@pytest.mark.parametrize("background", [True, False])
def test_cancelled_web_job_is_terminal(plugin, monkeypatch, background):
    async def check():
        started = asyncio.Event()

        async def blocked():
            started.set()
            await asyncio.sleep(30)

        monkeypatch.setattr(webui_api, "JOB_WAIT", 0 if background else 5)
        request = asyncio.create_task(plugin.web.run_job(blocked))
        await asyncio.wait_for(started.wait(), timeout=1)
        if background:
            ticket = await request
            assert ticket["pending"]
        task, = plugin.service.tasks
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        if background:
            result = (await plugin.web_status())["jobs"][ticket["job_id"]]
            assert not plugin.service.web_jobs[ticket["job_id"]]["pending"]
        else:
            result = await request
            assert not plugin.service.web_jobs
        assert result == {"ok": False, "error": "任务已取消"}
        await plugin.service.close()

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

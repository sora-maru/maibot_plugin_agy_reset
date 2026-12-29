import asyncio
import time
from datetime import datetime
from unittest.mock import AsyncMock

import pytest

from agy_reset_core.models import Subscription
from agy_reset_core.service import ResetService
from agy_reset_core.timer_parser import parse_duration, parse_timer
from agy_reset_core.translator import BEIJING


@pytest.mark.parametrize("text,minutes", [
    ("4h30m", 270), ("2h", 120), ("45m", 45), ("1d2h30m", 1590), ("3小时20分", 200), ("90分钟", 90),
    ("1天半", 2160), ("4 hours 25 minutes", 265), ("Resets in 4h 25m", 265),
    ("Quota resets in 3 hours 15 minutes", 195), ("将于 4小时12分钟 后重置", 252),
])
def test_relative(text, minutes):
    assert parse_duration(text) == minutes * 60
    assert parse_timer(text + " 测试", 1000) == (1000 + minutes * 60, "测试")


@pytest.mark.parametrize("text,hour,minute", [
    ("Reset at 18:30", 18, 30), ("Resets at 6:30 PM", 18, 30), ("Reset at 2026-12-29 18:30", 18, 30),
    ("下次重置时间：2026-12-29 20:00", 20, 0), ("18:30 重置", 18, 30), ("12:05 AM", 0, 5),
])
def test_absolute(text, hour, minute):
    now = datetime(2026, 12, 29, 12, tzinfo=BEIJING)
    due, label = parse_timer(text + " 备注", int(now.timestamp()))
    assert datetime.fromtimestamp(due, BEIJING) == now.replace(day=29 if hour >= 12 else 30, hour=hour, minute=minute)
    assert label == "备注"


@pytest.mark.parametrize("zone,day,hour,minute", [
    ("UTC+9", 1, 17, 30), ("UTC-05:00", 2, 7, 30), ("+05:30", 1, 21, 0),
])
def test_parenthesized_offsets(zone, day, hour, minute):
    now = datetime(2029, 1, 1, 12, tzinfo=BEIJING)
    due, label = parse_timer(f"18:30 ({zone}) 备注", int(now.timestamp()))
    assert datetime.fromtimestamp(due, BEIJING) == now.replace(day=day, hour=hour, minute=minute)
    assert label == "备注"
    with pytest.raises(ValueError, match="冲突"):
        parse_timer(f"18:30 ({zone}) 20:00", int(now.timestamp()))


@pytest.mark.parametrize("zone", ["America/New_York", "Unknown/Zone", "UTC+25:00"])
def test_unsupported_parenthesized_zone(zone):
    with pytest.raises(ValueError, match="时区"):
        parse_timer(f"18:30 ({zone})")


@pytest.mark.parametrize("start,limit", [("2029-01-01", "2039-01-01"), ("2028-02-29", "2038-02-28")])
def test_ten_calendar_year_limit(start, limit):
    now = int(datetime.fromisoformat(start + " 12:00").replace(tzinfo=BEIJING).timestamp())
    expected = int(datetime.fromisoformat(limit + " 12:00").replace(tzinfo=BEIJING).timestamp())
    assert parse_timer(limit + " 12:00", now) == (expected, "")
    with pytest.raises(ValueError, match="十年"):
        parse_timer(limit + " 12:01", now)
    with pytest.raises(ValueError, match="十年"):
        parse_timer(datetime.fromtimestamp(expected + 86400, BEIJING).strftime("%Y-%m-%d %H:%M"), now)


@pytest.mark.parametrize("text", ["-1h", "0m", "", "bad", "25:00", "2020-01-01 10:00", "2026-02-30 23:00"])
def test_invalid(text):
    with pytest.raises(ValueError):
        parse_timer(text)


def test_commands_and_acl(plugin, event):
    async def check():
        service = plugin.service
        await service.accept(event, True)
        service.state.stats = {"resets": 31}
        service.poll_once = AsyncMock(return_value=dict(ok=True, endpoints=3, successes=2, new_count=1, silent=False))
        assert "总次数 31" in (await plugin.handle_agy("room"))[1]
        assert event.url in (await plugin.handle_agy("room", matched_groups={"args": "历史 1"}))[1]
        assert "2/3" in (await plugin.handle_agy("room", text="/agy check"))[1]
        context = {"message": {"message_info": {"group_info": {"group_id": "g"}, "user_info": {"user_id": "a"}}}}
        assert "已订阅" in (await plugin.handle_agy_sub("room", args="reset promise", **context))[1]
        assert service.state.subscriptions["room"].event_types == ["reset", "promise"]
        plugin.config.commands.allow_group_sub_by_anyone = False
        assert "无权" in (await plugin.handle_agy_unsub("room", **context))[1]
        plugin.config.commands.admin_ids = ["other"]
        plugin.config.commands.allow_group_sub_by_anyone = True
        assert "无权" in (await plugin.handle_agy_sub("room", **context))[1]
        plugin.config.commands.admin_ids = ["a"]
        assert "已退订" in (await plugin.handle_agy_unsub("room", **context))[1]
        assert "已订阅" in (await plugin.handle_agy_sub("private", user_id="b", args="全部"))[1]
        assert "请选择" in (await plugin.handle_agy_sub("private", user_id="b", args="wrong"))[1]
        assert "已创建" in (await plugin.handle_agy_timer("room", args="45m 测试", **context))[1]
        timer_id = next(iter(service.state.timers))
        assert timer_id in (await plugin.handle_agy_timer("room", args="list", **context))[1]
        assert "找不到" in (await plugin.handle_agy_timer("room", args="del " + timer_id, user_id="b"))[1]
        assert "已取消" in (await plugin.handle_agy_timer("room", args="取消 " + timer_id, **context))[1]
        assert not service.timers_for(service.state.timers[timer_id].target)
        await service.close()

    asyncio.run(check())


@pytest.mark.parametrize("mode", ["lookup", "open", "failed", "disabled", "unavailable"])
def test_delivery_and_daily(plugin, mode):
    async def check():
        service = plugin.service
        chat, send = plugin.ctx.chat, plugin.ctx.send
        target = Subscription(stream_id="room", group_id="g", user_id="a")
        timer = service.set_timer(target, "1h", repeat_daily=True)
        when = timer.due_at
        if mode == "lookup":
            chat.get_stream_by_user_id.return_value = {"stream_id": "private"}
        elif mode == "failed":
            send.text.side_effect = [False, True]
        elif mode == "unavailable":
            chat.get_stream_by_user_id.side_effect = RuntimeError
            chat.open_session.side_effect = RuntimeError
        elif mode == "disabled":
            plugin.config.timer.prefer_private_delivery = False
        await asyncio.gather(service.check_timers(when), service.check_timers(when))
        assert timer.status == "pending" and timer.due_at == when + 86400 and not timer.last_error
        if mode in ("open", "lookup"):
            assert send.text.call_args.args[1] == "private" and not send.custom.called
            assert chat.open_session.called == (mode == "open")
        else:
            send.custom.assert_awaited_once_with("at", "a", "room")
            assert send.text.call_args.args[1] == "room"
        assert send.text.await_count == (2 if mode == "failed" else 1)
        assert service.store.load().timers[timer.timer_id].due_at == timer.due_at

    asyncio.run(check())


def test_quiet_restart_retries_and_filter(plugin, event, monkeypatch):
    async def check():
        service = plugin.service
        policy = service.settings.notification
        policy.quiet_start_hour, policy.quiet_end_hour = 23, 7
        assert service.quiet(23) and service.quiet(6) and not service.quiet(7) and not service.quiet(12)
        monkeypatch.setattr(service, "quiet", lambda: True)
        service.subscribe(Subscription(stream_id="off", enabled=False))
        service.subscribe(Subscription(stream_id="limits", event_types=["limit"]))
        for stream in ("retry", "ok"):
            service.subscribe(Subscription(stream_id=stream))
        await service.accept(event)
        assert len(service.state.pending_deliveries) == 2 and not plugin.ctx.send.text.called
        await service.close()
        service = ResetService(plugin.ctx, plugin.config, service.store.path)
        policy.quiet_end_hour = policy.quiet_start_hour
        policy.max_delivery_retries = 2
        plugin.ctx.send.text.side_effect = [False, True, RuntimeError(), True]
        service.kick_deliveries()
        await asyncio.gather(*service.tasks)
        entry, = service.state.pending_deliveries
        assert entry.retries == 1 and entry.next_at > time.time() + 50
        service.kick_deliveries()
        assert plugin.ctx.send.text.await_count == 2
        entry.next_at = 0
        service.kick_deliveries()
        await asyncio.gather(*service.tasks)
        assert entry.retries == 2 and entry.next_at > time.time() + 110
        entry.next_at = 0
        service.kick_deliveries()
        await asyncio.gather(*service.tasks)
        assert not service.state.pending_deliveries and plugin.ctx.send.text.await_count == 4
        plugin.ctx.llm.generate.assert_awaited_once()
        await service.close()

    asyncio.run(check())

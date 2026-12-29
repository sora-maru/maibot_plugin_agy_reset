import asyncio
from unittest.mock import AsyncMock

import pytest


def test_dashboard(plugin, event):
    async def check():
        await plugin.service.accept(event, True)
        assert (await plugin.web_events())["items"][0]["text"] == event.text
        assert (await plugin.web_status())["interval_seconds"] == 600
        for scope in ("all", "group", "private"):
            assert (await plugin.web_streams(scope))["items"] == []
        plugin.ctx.chat.get_stream_by_group_id = AsyncMock(return_value={"stream_id": "room"})
        assert (await plugin.web_streams(group_id="123"))["items"][0]["stream_id"] == "room"
        plugin.service.poll_once = AsyncMock(return_value={"ok": True, "new_count": 1})
        assert (await plugin.web_refresh())["new_count"] == 1
        assert "已宣布" in (await plugin.web_test_translation())["text"]
        assert (await plugin.web_status())["translator_status"]["total_success"] == 1
        assert not plugin.ctx.send.text.called
        await plugin.service.close()

    asyncio.run(check())


def test_subscription_management(plugin, event):
    async def check():
        await plugin.web_subscribe("room", label="测试", group_id="123", event_types="incident limit")
        await plugin.service.accept(event)
        assert not plugin.service.state.pending_deliveries
        item, = (await plugin.web_subscriptions())["items"]
        assert item["event_types"] == ["incident", "limit"] and item["chat_type"] == "group"
        await plugin.web_subscribe("room", label="更新", enabled=False, event_types="reset")
        item, = (await plugin.web_subscriptions())["items"]
        assert not item["enabled"] and item["label"] == "更新"
        await plugin.web_unsubscribe("room")
        assert not (await plugin.web_subscriptions())["items"]
        await plugin.service.close()

    asyncio.run(check())


def test_timer_management(plugin):
    async def check():
        created = await plugin.web_add_timer("room", "user", "Quota resets in 3 hours 15 minutes", group_id="123")
        timer_id = created["timer_id"]
        original, = (await plugin.web_timers())["items"]
        await plugin.web_edit_timer(timer_id, "room", "user", label="每日", repeat_daily=True)
        updated, = (await plugin.web_timers())["items"]
        assert updated["due_at"] == original["due_at"] and updated["repeat_daily"] and updated["label"] == "每日"
        await plugin.web_edit_timer(timer_id, "room", "user", "2h")
        assert (await plugin.web_timers())["items"][0]["due_at"] < original["due_at"]
        await plugin.web_cancel_timer(timer_id)
        assert not (await plugin.web_timers())["items"]
        await plugin.service.close()

    asyncio.run(check())


def test_validation(plugin):
    async def check():
        for operation in (plugin.web_streams("unknown"), plugin.web_subscribe(" "),
                          plugin.web_subscribe("room", event_types="oops"), plugin.web_unsubscribe("missing"),
                          plugin.web_add_timer("room", "", "1h"), plugin.web_add_timer("room", "user", "1h" * 101),
                          plugin.web_add_timer("room", "user", "tomorrow"), plugin.web_cancel_timer("missing"),
                          plugin.web_edit_timer("missing", "room", "user", "1h")):
            with pytest.raises(ValueError):
                await operation
        await plugin.service.close()

    asyncio.run(check())

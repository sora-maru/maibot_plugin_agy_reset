import asyncio
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest


class AtComponent:
    def __init__(self, target):
        self.target_user_id = target


async def invoke(plugin, command_text, **context):
    for entry in plugin.get_components():
        if entry["type"] != "COMMAND":
            continue
        metadata = entry["metadata"]
        match = re.search(metadata["command_pattern"], command_text)
        if match or command_text.startswith(tuple(metadata["aliases"])):
            handler = getattr(plugin, metadata["handler_name"])
            context.setdefault("text", command_text)
            return await handler("room", matched_groups=match.groupdict() if match else {}, **context)
    pytest.fail(f"未匹配命令：{command_text}")


@pytest.mark.parametrize("command_text,context", [
    ("/agy check", {}), ("@bot /agy check", {}), ("@bot agy check", {}), ("@bot 反重力 刷新", {}),
    ("agy check", {"message": {"processed_plain_text": "@bot agy check"}}),
    ("agy check", {"message": {"is_mentioned": True}}), ("agy check", {"message": {"is_at": True}}),
    ("agy check", {"is_mentioned": True}), ("agy check", {"is_at": True}),
    ("agy check", {"account_id": "42", "raw_message": SimpleNamespace(components=[AtComponent(42)])}),
    ("agy check", {"message": {"account_id": "42", "raw_message": {"components": [
        {"type": "AtComponent", "target_user_id": "42"}]}}}),
    ("agy check", {"message": {"account_id": "42", "raw_message": [
        {"type": "text", "data": "  "}, {"type": "at", "data": {"target_user_id": "42"}}]}}),
])
def test_refresh_trigger(plugin, command_text, context):
    plugin.config.commands.admin_ids = ["admin"]
    plugin.service.poll_once = AsyncMock(return_value=dict(ok=True, endpoints=1, successes=1, new_count=0))
    result = asyncio.run(invoke(plugin, command_text, user_id="admin", **context))
    assert result[0] and "全部成功" in result[1] and result[2] == 2
    plugin.service.poll_once.assert_awaited_once()


def test_mention_and_slash_share_refresh_limits(plugin):
    async def check():
        plugin.config.commands.admin_ids = ["admin"]
        plugin.service.poll_once = AsyncMock(return_value=dict(ok=True, endpoints=1, successes=1, new_count=0))
        assert "无权" in (await invoke(plugin, "@bot agy check", user_id="member"))[1]
        plugin.service.poll_once.assert_not_called()
        assert "全部成功" in (await invoke(plugin, "/agy check", user_id="admin"))[1]
        assert "冷却" in (await invoke(plugin, "@bot agy check", user_id="admin"))[1]
        plugin.service.poll_once.assert_awaited_once()

    asyncio.run(check())


@pytest.mark.parametrize("stripped", [True, False])
def test_mentioned_subscription_and_timer(plugin, stripped):
    async def check():
        plugin.config.commands.admin_ids = ["admin"]
        for command, expected in [("agy_sub", "已订阅"), ("agy_unsub", "已退订"), ("agy_timer 2h", "已创建"),
                                  ("反重力倒计时 2h", "已创建")]:
            original = "@bot " + command
            result = await invoke(plugin, command if stripped else original, text=original, user_id="admin",
                                  group_id="group", message={"processed_plain_text": original})
            assert expected in result[1]
        assert not plugin.service.state.subscriptions and len(plugin.service.state.timers) == 2

    asyncio.run(check())


@pytest.mark.parametrize("group_id", ["group", ""])
@pytest.mark.parametrize("text", ["agy 今天炸了", "反重力 额度够用吗", "额度重置 了吗", "额度提醒 怎么用",
                                  "agy check", "agy_sub", "agy_unsub", "agy_timer 2h", "反重力怎么样"])
def test_ordinary_chat_passes_through(plugin, group_id, text):
    plugin.config.commands.admin_ids = ["admin"]
    plugin.service.poll_once = AsyncMock()
    result = asyncio.run(invoke(plugin, text, group_id=group_id, user_id="admin", is_at="false"))
    assert result == (False, "", 0)
    plugin.ctx.send.text.assert_not_called()
    plugin.service.poll_once.assert_not_called()
    assert not plugin.service.store.path.exists()


@pytest.mark.parametrize("raw", [
    SimpleNamespace(components=[AtComponent("other")]),
    {"components": [{"type": "at", "target_user_id": "other"}, {"type": "at", "target_user_id": "bot"}]},
    [{"type": "at", "data": {"target_user_id": "other"}}],
    [{"type": "text", "data": "agy "}, {"type": "at", "data": {"target_user_id": "bot"}}],
])
def test_structured_mention_overrides_text_and_flags(plugin, raw):
    message = {"account_id": "bot", "raw_message": raw, "is_mentioned": True}
    result = asyncio.run(invoke(plugin, "@其他群友 agy", group_id="group", message=message, is_at=True))
    assert result == (False, "", 0)
    plugin.ctx.send.text.assert_not_called()

import asyncio
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest


class AtComponent:
    def __init__(self, target):
        self.target_user_id = target


def find_command(plugin, text):
    for entry in plugin.get_components():
        if entry["type"] != "COMMAND":
            continue
        metadata = entry["metadata"]
        match = re.search(metadata["command_pattern"], text)
        if match or text.startswith(tuple(metadata["aliases"])):
            return entry, match.groupdict() if match else {}
    return None


def bot_message(command):
    return {"processed_plain_text": "@bot " + command, "account_id": "42", "raw_message": [
        {"type": "text", "data": "  "}, {"type": "at", "data": {"target_user_id": "42"}},
        {"type": "text", "data": " " + command},
    ]}


async def invoke(plugin, command, expected, user="admin"):
    message = bot_message(command)
    result = await plugin.agy_at_command_rewrite(message=message)
    assert result["action"] == "continue"
    updated = result["modified_kwargs"]["message"]
    assert updated == {**message, "processed_plain_text": "/" + command.removeprefix("/")}
    assert message == bot_message(command)
    text = updated["processed_plain_text"]
    entry, groups = find_command(plugin, text)
    assert entry["name"] == expected
    handler = getattr(plugin, entry["metadata"]["handler_name"])
    return await handler("room", text=text, matched_groups=groups, message=updated, group_id="group", user_id=user)


@pytest.mark.parametrize("command", ["agy check", "反重力 刷新", "/agy check"])
def test_mention_and_slash_share_refresh_limits(plugin, command):
    async def check():
        plugin.config.commands.admin_ids = ["admin"]
        plugin.service.poll_once = AsyncMock(return_value=dict(ok=True, endpoints=1, successes=1, new_count=0))
        assert "无权" in (await invoke(plugin, command, "agy", user="member"))[1]
        plugin.service.poll_once.assert_not_called()
        assert "全部成功" in (await invoke(plugin, command, "agy"))[1]
        assert "冷却" in (await invoke(plugin, command, "agy"))[1]
        assert "冷却" in (await plugin.handle_agy("room", text="/agy check", user_id="admin"))[1]
        plugin.service.poll_once.assert_awaited_once()

    asyncio.run(check())


def test_repeated_bot_mentions_refresh(plugin):
    message = bot_message("agy check")
    message["processed_plain_text"] = "@bot @bot agy check"
    message["raw_message"][2:2] = [{"type": "text", "data": " "}, AtComponent(42)]
    plugin.config.commands.admin_ids = ["admin"]
    plugin.service.poll_once = AsyncMock(return_value=dict(ok=True, endpoints=1, successes=1, new_count=0))
    result = asyncio.run(plugin.agy_at_command_rewrite(message))
    text = result["modified_kwargs"]["message"]["processed_plain_text"]
    assert text == "/agy check"
    assert "全部成功" in asyncio.run(plugin.handle_agy("room", text=text, user_id="admin"))[1]
    plugin.service.poll_once.assert_awaited_once()
    message["raw_message"][3] = AtComponent("other")
    assert asyncio.run(plugin.agy_at_command_rewrite(message)) == {"action": "continue"}


def test_mentioned_subscription_and_timer(plugin):
    async def check():
        plugin.config.commands.admin_ids = ["admin"]
        assert "已订阅" in (await invoke(plugin, "agy_sub", "agy_sub"))[1]
        assert "已退订" in (await invoke(plugin, "agy_unsub", "agy_unsub"))[1]
        for command in ("agy_timer 2h", "反重力倒计时 2h"):
            assert "已创建" in (await invoke(plugin, command, "agy_timer"))[1]
        assert not plugin.service.state.subscriptions and len(plugin.service.state.timers) == 2

    asyncio.run(check())


@pytest.mark.parametrize("text", ["agy 今天炸了", "反重力 怎么用", "反重力 额度够用吗", "额度重置 了吗", "额度提醒 怎么用",
                                  "agy check", "agy_sub", "agy_unsub", "agy_timer 2h", "反重力倒计时 2h", "反重力怎么样",
                                  "@other agy", "@other agy_timer 2h", "@other /agy check"])
def test_no_host_command_match(plugin, text):
    message = {"processed_plain_text": text, "is_at": False, "is_mentioned": False,
               "raw_message": [{"type": "text", "data": text}]}
    assert asyncio.run(plugin.agy_at_command_rewrite(message)) == {"action": "continue"}
    assert find_command(plugin, text) is None
    assert not plugin.service.state.timers and not plugin.service.store.path.exists()
    plugin.ctx.send.text.assert_not_called()


@pytest.mark.parametrize("raw", [
    SimpleNamespace(components=[AtComponent("other")]),
    {"components": [{"type": "at", "target_user_id": "other"}, {"type": "at", "target_user_id": "bot"}]},
    [{"type": "at", "data": {"target_user_id": "other"}}],
    [{"type": "text", "data": "agy "}, {"type": "at", "data": {"target_user_id": "bot"}}],
])
def test_structured_mention_overrides_flags(plugin, raw):
    message = {"account_id": "bot", "raw_message": raw, "is_mentioned": True, "is_at": True,
               "processed_plain_text": "@其他群友 agy_timer 2h"}
    assert asyncio.run(plugin.agy_at_command_rewrite(message)) == {"action": "continue"}
    assert find_command(plugin, message["processed_plain_text"]) is None


@pytest.mark.parametrize("context", [
    {"is_at": True}, {"is_mentioned": True},
    {"account_id": "42", "raw_message": SimpleNamespace(components=[AtComponent(42)])},
    {"account_id": "42", "raw_message": {"components": [{"type": "AtComponent", "target_user_id": "42"}]}},
])
def test_mention_signals(plugin, context):
    message = {**context, "processed_plain_text": "@bot agy check"}
    result = asyncio.run(plugin.agy_at_command_rewrite(message))
    assert result["modified_kwargs"]["message"]["processed_plain_text"] == "/agy check"


def test_bot_card_with_spaces(plugin):
    message = bot_message("agy check")
    message["raw_message"][1]["data"]["target_user_cardname"] = "额度 助手"
    message["processed_plain_text"] = "@额度 助手 agy check"
    result = asyncio.run(plugin.agy_at_command_rewrite(message))
    assert result["modified_kwargs"]["message"]["processed_plain_text"] == "/agy check"


@pytest.mark.parametrize("message", [None, "invalid", {"processed_plain_text": "@other agy", "is_at": "true"},
                                     bot_message("闲聊"), bot_message("/其他插件"), bot_message("agy_subscribe")])
def test_ignore_non_commands(plugin, message):
    assert asyncio.run(plugin.agy_at_command_rewrite(message)) == {"action": "continue"}


@pytest.mark.parametrize("section", ["plugin", "commands"])
def test_disabled_hook(plugin, section):
    getattr(plugin.config, section).enabled = False
    assert asyncio.run(plugin.agy_at_command_rewrite(bot_message("agy"))) == {"action": "continue"}

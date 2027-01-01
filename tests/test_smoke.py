import asyncio
import inspect
import json
import os
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import maibot_sdk
from maibot_sdk import CONFIG_RELOAD_SCOPE_SELF, MaiBotPlugin
from maibot_sdk.capabilities.send import SendCapability

from agy_reset_core import service
from agy_reset_core.models import NormalizedEvent, PluginState, SourceStatus, Subscription
from agy_reset_core.sources import parse
from agy_reset_core.storage import StateStore
from agy_reset_core.translator import Translator
from config import AgyResetConfig
from plugin import create_plugin
from tools.check_host_contract import check_icon


ROOT = Path(__file__).resolve().parents[1]
HAN = re.compile("[一-鿿]")


def test_manifest():
    if sdk := os.getenv("MAIBOT_PLUGIN_SDK_PATH"):
        assert Path(maibot_sdk.__file__).resolve().is_relative_to(Path(sdk).resolve())
    data = json.loads((ROOT / "_manifest.json").read_text("utf-8"))
    assert data["manifest_version"] == 2 and data["version"] == "0.1.2"
    check_icon(ROOT, data)
    assert data["id"] == "github.sora-maru.agy-reset" and data["plugin_type"] == "tool"
    assert data["name"] == "Antigravity 额度重置与状态提醒助手"
    assert data["license"] == "MIT" and data["author"]["name"] == "sora-maru"
    assert data["host_application"] == {"min_version": "1.4.8", "max_version": "1.5.99"}
    assert data["sdk"] == {"min_version": "2.23.0", "max_version": "2.99.99"}
    assert data["dependencies"] == [{"type": "python_package", "name": "aiohttp", "version_spec": ">=3.9,<4"}]
    assert data["i18n"] == {"default_locale": "zh-CN", "supported_locales": ["zh-CN"]}
    assert set(data["capabilities"]) == {
        "send.text", "send.custom", "llm.generate", "chat.get_all_streams", "chat.get_group_streams",
        "chat.get_private_streams", "chat.get_stream_by_user_id", "chat.get_stream_by_group_id", "chat.open_session",
    }


def test_config_labels():
    plugin = create_plugin()
    defaults = plugin.get_default_config()
    plugin.set_plugin_config(defaults)
    assert isinstance(plugin.config, AgyResetConfig)
    assert plugin.config.model_dump() == defaults
    assert defaults["monitor"]["silent_baseline_on_first_run"] is True
    sections = plugin.get_webui_config_schema()["sections"]
    assert set(sections) == {"plugin", "monitor", "ai_translation", "notification", "timer", "commands"}
    for order, (key, field) in enumerate(AgyResetConfig.model_fields.items()):
        section = sections[key]
        assert section["order"] == field.annotation.__ui_order__ == order
        assert section["title"] == field.annotation.__ui_label__ == field.json_schema_extra["label"]
        assert HAN.search(section["title"]) and HAN.search(section["description"]) and HAN.search(field.description)
        for name, entry in field.annotation.model_fields.items():
            rendered = section["fields"][name]
            assert rendered["label"] == entry.json_schema_extra["label"]
            assert HAN.search(rendered["label"]) and HAN.search(rendered["description"]) and HAN.search(entry.description)


def test_commands():
    components = create_plugin().get_components()
    hook, = [item for item in components if item["type"] == "HOOK_HANDLER"]
    assert hook["name"] == "agy_at_command_rewrite" and hook["metadata"]["hook"] == "chat.receive.after_process"
    commands = {item["name"]: item["metadata"] for item in components if item["type"] == "COMMAND"}
    assert list(commands) == ["agy_sub", "agy_unsub", "agy_timer", "agy"]
    aliases = {"agy": ["反重力", "额度重置", "agy状态", "额度状态"], "agy_sub": ["订阅反重力", "订阅重置", "订阅额度"],
               "agy_unsub": ["退订反重力", "取消订阅重置", "取消订阅额度"], "agy_timer": ["反重力倒计时", "额度提醒", "额度倒计时"]}
    for name, metadata in commands.items():
        assert metadata["aliases"] == []
        for keyword in (name, *aliases[name]):
            request = keyword + (" 30分钟" if name == "agy_timer" else "")
            assert not any(re.search(info["command_pattern"], request) for info in commands.values())
            assert [key for key, info in commands.items() if re.search(info["command_pattern"], "/" + request)] == [name]


def test_webui_external_links():
    html = (ROOT / "webui/index.html").read_text("utf-8")
    assert "iframe" not in html.lower()
    assert len(re.findall(r"\bhref\s*=", html, re.I)) == 1
    guard = "const url=new URL(item.url);if(['https:','http:'].includes(url.protocol)){"
    assert "link.href=url.href;" in html.split(guard, 1)[1].split("}", 1)[0]
    assert "link.rel='noopener noreferrer'" in html


def test_send_details(plugin):
    async def check():
        bridge = SimpleNamespace(call_capability=AsyncMock())
        sender = SendCapability(bridge)
        for sent in (False, True):
            details = {"sent": sent, "message_id": "123" if sent else None, "post_delivery_errors": ["storage"]}
            bridge.call_capability.return_value = details
            assert await sender.text("test", "room", return_details=True) == details
            assert await sender.custom("at", "user", "room", return_details=True) == details
            assert bridge.call_capability.call_args.kwargs["return_details"] is True
            plugin.ctx.send.text.return_value = details
            assert await plugin.service.send("test", "room") is sent
            assert (await plugin.handle_agy("room", text="/agy"))[0] is sent
            assert details["post_delivery_errors"] == ["storage"]

    asyncio.run(check())


def test_private_webui_bindings():
    ui = json.loads((ROOT / "webui.json").read_text("utf-8"))
    assert ui["schema_version"] == 2 and ui["required_capabilities"] == ["custom_pages"]
    page, = ui["pages"]
    assert page["mode"] == "custom" and page["layout"] == "viewport" and page["entry"] == "webui/index.html"
    html = (ROOT / page["entry"]).read_text("utf-8")
    assert "await maibot.ready" in html and "maibot.query('status'" in html
    plugin = create_plugin()
    apis = {item["name"]: item["metadata"] for item in plugin.get_components() if item["type"] == "API"}
    bindings = [*page["queries"].values(), *page["actions"].values()]
    assert set(apis) == {binding["api"] for binding in bindings} and len(apis) == len(bindings) == 12
    for binding in bindings:
        meta = apis[binding["api"]]
        assert meta["public"] is False
        parameters = inspect.signature(getattr(plugin, meta["handler_name"])).parameters
        assert set(parameters) == set(binding.get("parameters", {}))
        for name, param in parameters.items():
            assert (param.default is inspect.Parameter.empty) == binding["parameters"][name]["required"]


def test_lifecycle(tmp_path):
    async def check():
        plugin = create_plugin()
        assert isinstance(plugin, MaiBotPlugin)
        plugin.set_plugin_config({})
        plugin._ctx = SimpleNamespace(paths=SimpleNamespace(data_dir=tmp_path), logger=Mock(), send=SimpleNamespace(text=AsyncMock(return_value=True)))
        await plugin.on_load()
        assert (await plugin.web_status())["running"] is True
        session = plugin.service.session
        assert len(plugin.tasks) == 2
        assert (await plugin.web_subscribe("demo"))["ok"]
        assert (await plugin.handle_agy("demo", text="/agy"))[0]
        updated = plugin.get_default_config()
        updated["monitor"]["interval_seconds"] = 90
        updated["commands"]["enabled"] = False
        plugin.set_plugin_config(updated)
        await plugin.on_config_update(CONFIG_RELOAD_SCOPE_SELF, updated, "2")
        assert (await plugin.web_status())["interval_seconds"] == 90
        assert not (await plugin.handle_agy("demo", text="/agy"))[0]
        await plugin.on_unload()
        assert plugin.service is None and not plugin.tasks and session.closed
        assert (tmp_path / "state.json").is_file()

    asyncio.run(check())


def test_sources_and_storage(tmp_path):
    tweet = "2137657618319728735"
    source = {"id": tweet, "text": "Reset 🚀"}
    latest = {"kind": "reset", "source": source}
    status = {"last_reset": latest, "service_status": {"active_incidents": [{"id": "abc", "title": "Outage"}]}}
    first, incident = parse("status", json.dumps(status).encode())
    other, = parse("monitor", json.dumps({"events": [dict(source, kind="announced")]}, ensure_ascii=False).encode())
    history, = parse("resets", json.dumps({"data": [latest]}).encode())
    assert first.dedup_key == other.dedup_key == history.dedup_key == "x:" + tweet
    assert other.text == source["text"] and incident.dedup_key == "incident:abc"
    store = StateStore(tmp_path / "data" / "state.json")
    state = store.load()
    assert state == PluginState()
    state.events[first.dedup_key] = first
    store.save(state)
    assert store.load() == state


def test_translation_single_flight():
    async def check():
        generate = AsyncMock(side_effect=[TimeoutError(), {"success": True, "response": " "}])
        translator = Translator(SimpleNamespace(llm=SimpleNamespace(generate=generate)))
        event = NormalizedEvent(dedup_key="x:1", kind="reset", text="Reset")
        settings = AgyResetConfig().ai_translation
        results = await asyncio.gather(*(translator.translate(event, settings) for _ in range(4)))
        assert all(item.degraded and item.text == "Reset" for item in results)
        assert (await translator.translate(event, settings)).degraded
        assert generate.await_count == 2
        await translator.close()

    asyncio.run(check())


def test_baseline_and_first_arrival(monkeypatch):
    async def check():
        settings = AgyResetConfig()
        settings.ai_translation.enabled = False
        delivered = asyncio.Event()
        send = AsyncMock(side_effect=lambda *_: delivered.set())
        runner = service.ResetService(SimpleNamespace(send=SimpleNamespace(text=send)), settings)
        runner.state.subscriptions["demo"] = Subscription(stream_id="demo", platform="qq")
        phase = "failed"

        async def fetch(session, endpoint, timeout):
            if phase == "failed":
                return SourceStatus(endpoint=endpoint, ok=False), []
            if phase == "new" and endpoint != "monitor":
                await asyncio.wait_for(delivered.wait(), timeout=2)
            event = NormalizedEvent(dedup_key=phase, kind="reset", text="Reset", plans=[] if endpoint == "monitor" else ["Pro"])
            return SourceStatus(endpoint=endpoint, ok=True), [event]

        monkeypatch.setattr(service, "fetch", fetch)
        await runner.poll_once(None)
        assert not runner.state.baseline_complete
        phase = "baseline"
        await runner.poll_once(None)
        assert runner.state.baseline_complete and not send.called
        phase = "new"
        await runner.poll_once(None)
        assert runner.state.events["new"].plans == ["Pro"]
        send.assert_awaited_once()
        await runner.close()

    asyncio.run(check())

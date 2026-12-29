import re
from pathlib import Path

from maibot_sdk import API, CONFIG_RELOAD_SCOPE_SELF, Command, HookHandler, MaiBotPlugin

if __package__:
    from .agy_reset_core.commands import execute, mentioned_command
    from .agy_reset_core.service import ResetService
    from .agy_reset_core.webui_api import WebUI
    from .config import AgyResetConfig
else:
    from agy_reset_core.commands import execute, mentioned_command
    from agy_reset_core.service import ResetService
    from agy_reset_core.webui_api import WebUI
    from config import AgyResetConfig


def command_pattern(names: str) -> str:
    return rf"^\s*/(?:{names})(?:\s+(?P<args>[\s\S]*))?$"


COMMAND_PATTERNS = {
    "agy": command_pattern("agy|反重力|额度重置|agy状态|额度状态"),
    "agy_sub": command_pattern("agy_sub|订阅反重力|订阅重置|订阅额度"),
    "agy_unsub": command_pattern("agy_unsub|退订反重力|取消订阅重置|取消订阅额度"),
    "agy_timer": command_pattern("agy_timer|反重力倒计时|额度提醒|额度倒计时"),
}


class AgyResetPlugin(MaiBotPlugin):
    config_model = AgyResetConfig
    service: ResetService | None = None

    def get_components(self) -> list[dict]:
        order = {"agy_sub": 0, "agy_unsub": 1, "agy_timer": 2, "agy": 3}
        return sorted(super().get_components(), key=lambda item: order.get(item["name"], 99))

    async def on_load(self) -> None:
        directory = getattr(getattr(self.ctx, "paths", None), "data_dir", Path(__file__).parent / "data")
        self.service = ResetService(self.ctx, self.config, Path(directory) / "state.json")
        self.tasks = self.service.tasks
        self.service.start()

    async def on_unload(self) -> None:
        if self.service is not None:
            await self.service.close()
            self.service = None

    async def on_config_update(self, scope: str, config_data: dict[str, object], version: str) -> None:
        if scope == CONFIG_RELOAD_SCOPE_SELF and self.service is not None:
            await self.service.reload(self.config)

    @property
    def web(self) -> WebUI:
        if self.service is None:
            raise RuntimeError("插件尚未加载")
        return WebUI(self.service)

    @HookHandler("chat.receive.after_process", name="agy_at_command_rewrite",
                 description="将 @机器人 的免斜杠反重力指令重写为标准 / 命令")
    async def agy_at_command_rewrite(self, message=None, **kwargs) -> dict:
        if not self.config.plugin.enabled or not self.config.commands.enabled or not isinstance(message, dict):
            return {"action": "continue"}
        stripped = mentioned_command(message)
        if not stripped:
            return {"action": "continue"}
        command = stripped if stripped.startswith("/") else "/" + stripped
        if not any(re.fullmatch(pattern, command) for pattern in COMMAND_PATTERNS.values()):
            return {"action": "continue"}
        updated = dict(message)
        updated["processed_plain_text"] = command
        return {"action": "continue", "modified_kwargs": {"message": updated}}

    async def _command(self, name: str, stream_id: str, context: dict) -> tuple[bool, str, int]:
        service = self.service
        if not service or not service.active or not stream_id or not self.config.plugin.enabled or not self.config.commands.enabled:
            return False, "", 0
        raw = context.get("text") or (context.get("message") or {}).get("processed_plain_text") or ""
        match = re.fullmatch(COMMAND_PATTERNS[name], raw)
        if not match:
            return False, "", 0
        if not context.get("matched_groups"):
            context["matched_groups"] = match.groupdict()
        with service.operation() as generation:
            try:
                text = await execute(service, name, stream_id, context)
            except ValueError as error:
                text = str(error)
            if not service.active or service._generation != generation:
                return False, "", 0
            sent = await self.ctx.send.text(text, stream_id)
            if sent and service.active and service._generation == generation:
                return True, text, 2
            return False, "", 0

    @Command("agy", description="查询额度和历史，管理员可手动刷新", aliases=[],
             pattern=COMMAND_PATTERNS["agy"])
    async def handle_agy(self, stream_id: str = "", **kwargs: object) -> tuple[bool, str, int]:
        return await self._command("agy", stream_id, kwargs)

    @Command("agy_sub", description="订阅通知", aliases=[],
             pattern=COMMAND_PATTERNS["agy_sub"])
    async def handle_agy_sub(self, stream_id: str = "", **kwargs: object) -> tuple[bool, str, int]:
        return await self._command("agy_sub", stream_id, kwargs)

    @Command("agy_unsub", description="退订通知", aliases=[],
             pattern=COMMAND_PATTERNS["agy_unsub"])
    async def handle_agy_unsub(self, stream_id: str = "", **kwargs: object) -> tuple[bool, str, int]:
        return await self._command("agy_unsub", stream_id, kwargs)

    @Command("agy_timer", description="个人倒计时", aliases=[],
             pattern=COMMAND_PATTERNS["agy_timer"])
    async def handle_agy_timer(self, stream_id: str = "", **kwargs: object) -> tuple[bool, str, int]:
        return await self._command("agy_timer", stream_id, kwargs)

    @API("agy_web_status", description="监控概况", public=False)
    async def web_status(self) -> dict:
        return self.web.status()

    @API("agy_web_events", description="事件列表", public=False)
    async def web_events(self, offset: int = 0) -> dict:
        return self.web.events(offset)

    @API("agy_web_subscriptions", description="订阅列表", public=False)
    async def web_subscriptions(self, offset: int = 0) -> dict:
        return self.web.subscriptions(offset)

    @API("agy_web_timers", description="倒计时列表", public=False)
    async def web_timers(self, offset: int = 0) -> dict:
        return self.web.timers(offset)

    @API("agy_web_streams", description="会话查询", public=False)
    async def web_streams(self, scope: str = "all", platform: str = "qq", group_id: str = "", offset: int = 0) -> dict:
        return await self.web.streams(scope=scope, platform=platform, group_id=group_id, offset=offset)

    @API("agy_web_refresh", description="立即拉取", public=False)
    async def web_refresh(self) -> dict:
        return await self.web.refresh()

    @API("agy_web_test_translation", description="测试翻译", public=False)
    async def web_test_translation(self) -> dict:
        return await self.web.test_translation()

    @API("agy_web_subscribe", description="新增或编辑订阅", public=False)
    async def web_subscribe(
        self, stream_id: str, platform: str = "qq", group_id: str = "",
        label: str = "", user_id: str = "", event_types: str = "",
        enabled: bool = True,
    ) -> dict:
        return await self.web.subscribe(
            stream_id=stream_id, platform=platform, group_id=group_id, label=label,
            user_id=user_id, event_types=event_types, enabled=enabled,
        )

    @API("agy_web_unsubscribe", description="退订", public=False)
    async def web_unsubscribe(self, stream_id: str) -> dict:
        return await self.web.unsubscribe(stream_id=stream_id)

    @API("agy_web_add_timer", description="新增倒计时", public=False)
    async def web_add_timer(
        self, stream_id: str, user_id: str, duration: str,
        platform: str = "qq", group_id: str = "", label: str = "",
        repeat_daily: bool = False,
    ) -> dict:
        return await self.web.timer(
            stream_id=stream_id, user_id=user_id, duration=duration, platform=platform,
            group_id=group_id, label=label, repeat_daily=repeat_daily,
        )

    @API("agy_web_edit_timer", description="编辑倒计时", public=False)
    async def web_edit_timer(
        self, timer_id: str, stream_id: str, user_id: str,
        duration: str = "", platform: str = "qq", group_id: str = "",
        label: str = "", repeat_daily: bool = False,
    ) -> dict:
        return await self.web.timer(
            timer_id=timer_id, stream_id=stream_id, user_id=user_id, duration=duration,
            platform=platform, group_id=group_id, label=label, repeat_daily=repeat_daily,
        )

    @API("agy_web_cancel_timer", description="删除倒计时", public=False)
    async def web_cancel_timer(self, timer_id: str) -> dict:
        return await self.web.cancel_timer(timer_id=timer_id)


def create_plugin() -> AgyResetPlugin:
    return AgyResetPlugin()

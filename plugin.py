from __future__ import annotations

from typing import cast

from maibot_sdk import API, CONFIG_RELOAD_SCOPE_SELF, Command, MaiBotPlugin

if __package__:
    from .agy_reset_core.service import ResetService
    from .agy_reset_core.webui_api import WebUI
    from .config import AgyResetConfig
else:
    from agy_reset_core.service import ResetService
    from agy_reset_core.webui_api import WebUI
    from config import AgyResetConfig


class AgyResetPlugin(MaiBotPlugin):
    config_model = AgyResetConfig
    service: ResetService | None = None

    async def on_load(self) -> None:
        self.service = ResetService(self.ctx, cast(AgyResetConfig, self.config))
        self.ctx.logger.info("额度提醒助手已加载，当前为只读预览。")

    async def on_unload(self) -> None:
        if self.service is not None:
            await self.service.close()
            self.service = None

    async def on_config_update(self, scope: str, config_data: dict[str, object], version: str) -> None:
        if scope == CONFIG_RELOAD_SCOPE_SELF and self.service is not None:
            self.service.settings = cast(AgyResetConfig, self.config)

    @property
    def web(self) -> WebUI:
        if self.service is None:
            raise RuntimeError("插件尚未加载")
        return WebUI(self.service)

    async def _reply(self, stream_id: str, text: str) -> tuple[bool, str, int]:
        settings = cast(AgyResetConfig, self.config)
        if not stream_id or not settings.plugin.enabled or not settings.commands.enabled:
            return False, "", 0
        sent = await self.ctx.send.text(text, stream_id)
        return (True, text, 2) if sent else (False, "", 0)

    @Command("agy", description="查询额度公告状态", aliases=["额度状态"],
             pattern=r"^\s*(?:/agy|/?额度状态)\s*$")
    async def handle_agy(self, stream_id: str = "", **kwargs: object) -> tuple[bool, str, int]:
        return await self._reply(stream_id, "额度监控尚未启动。实际到账请查看 Settings → Usage 或 /usage。")

    @Command("agy_sub", description="订阅额度通知", aliases=["订阅额度"],
             pattern=r"^\s*(?:/agy_sub|/?订阅额度)\s*$")
    async def handle_agy_sub(self, stream_id: str = "", **kwargs: object) -> tuple[bool, str, int]:
        return await self._reply(stream_id, "订阅额度通知功能尚未开放。")

    @Command("agy_unsub", description="取消额度订阅", aliases=["取消订阅额度"],
             pattern=r"^\s*(?:/agy_unsub|/?取消订阅额度)\s*$")
    async def handle_agy_unsub(self, stream_id: str = "", **kwargs: object) -> tuple[bool, str, int]:
        return await self._reply(stream_id, "取消额度订阅功能尚未开放。")

    @Command("agy_timer", description="设置个人倒计时", aliases=["额度倒计时"],
             pattern=r"^\s*(?:/agy_timer|/?额度倒计时)(?:\s+(?P<duration>\S+))?\s*$")
    async def handle_agy_timer(self, stream_id: str = "", **kwargs: object) -> tuple[bool, str, int]:
        return await self._reply(stream_id, "设置个人倒计时功能尚未开放。用法示例：/额度倒计时 30分钟。")

    @API("agy_web_status", description="查询监控概况", public=False)
    async def web_status(self) -> dict:
        return self.web.status()

    @API("agy_web_events", description="查询公告", public=False)
    async def web_events(self) -> dict:
        return self.web.items("events")

    @API("agy_web_subscriptions", description="查询订阅", public=False)
    async def web_subscriptions(self) -> dict:
        return self.web.items("subscriptions")

    @API("agy_web_timers", description="查询提醒", public=False)
    async def web_timers(self) -> dict:
        return self.web.items("timers")

    @API("agy_web_streams", description="查询会话", public=False)
    async def web_streams(self, scope: str = "all", platform: str = "qq") -> dict:
        return await self.web.streams(scope, platform)

    @API("agy_web_refresh", description="手动轮询", public=False)
    async def web_refresh(self) -> dict:
        return self.web.unavailable()

    @API("agy_web_subscribe", description="订阅通知", public=False)
    async def web_subscribe(self, stream_id: str) -> dict:
        return self.web.unavailable()

    @API("agy_web_unsubscribe", description="取消订阅", public=False)
    async def web_unsubscribe(self, stream_id: str) -> dict:
        return self.web.unavailable()

    @API("agy_web_add_timer", description="添加倒计时", public=False)
    async def web_add_timer(self, stream_id: str, user_id: str, duration: str) -> dict:
        return self.web.unavailable()

    @API("agy_web_cancel_timer", description="取消倒计时", public=False)
    async def web_cancel_timer(self, timer_id: str) -> dict:
        return self.web.unavailable()


def create_plugin() -> AgyResetPlugin:
    return AgyResetPlugin()

from .service import ResetService


class WebUI:
    def __init__(self, service: ResetService):
        self.service = service

    def status(self) -> dict:
        state = self.service.state
        settings = self.service.settings.monitor
        return {
            "running": False,
            "baseline_complete": state.baseline_complete,
            "interval_seconds": settings.interval_seconds,
            "geminireset": settings.geminireset_enabled,
            "antigravityreset": settings.antigravityreset_enabled,
            "subscriptions": len(state.subscriptions),
            "timers": len(state.timers),
        }

    def items(self, name: str) -> dict:
        records = getattr(self.service.state, name)
        return {"items": [record.model_dump(mode="json") for record in records.values()]}

    async def streams(self, scope: str, platform: str) -> dict:
        chat = self.service.ctx.chat
        lookup = {"all": chat.get_all_streams, "group": chat.get_group_streams, "private": chat.get_private_streams}
        if scope not in lookup:
            raise ValueError("会话类型无效")
        return {"items": await lookup[scope](platform)}

    @staticmethod
    def unavailable() -> dict:
        return {"ok": False, "message": "只读预览，暂未开放此操作。"}

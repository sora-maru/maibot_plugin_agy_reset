from pydantic import BaseModel, Field


class NormalizedEvent(BaseModel):
    dedup_key: str
    kind: str
    text: str
    at: str = ""
    url: str = ""
    models: list[str] = Field(default_factory=list)
    plans: list[str] = Field(default_factory=list)
    verification: object | None = None

    def enrich(self, other: "NormalizedEvent") -> None:
        for name in ("at", "url", "models", "plans", "verification"):
            if not getattr(self, name) and getattr(other, name):
                setattr(self, name, getattr(other, name))


class SourceStatus(BaseModel):
    endpoint: str
    ok: bool
    error: str = ""


class Subscription(BaseModel):
    stream_id: str
    platform: str
    user_id: str = ""
    group_id: str = ""


class TimerItem(BaseModel):
    timer_id: str
    target: Subscription
    due_at: int


class TranslationResult(BaseModel):
    text: str
    degraded: bool = False


class PluginState(BaseModel):
    baseline_complete: bool = False
    events: dict[str, NormalizedEvent] = Field(default_factory=dict)
    sources: dict[str, SourceStatus] = Field(default_factory=dict)
    subscriptions: dict[str, Subscription] = Field(default_factory=dict)
    timers: dict[str, TimerItem] = Field(default_factory=dict)

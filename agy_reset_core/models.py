from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field, ValidationError, field_validator


TYPES = {"reset": "额度重置", "promise": "官方预告", "limit": "规则变更", "incident": "服务故障"}


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def translation_stats() -> dict[str, Any]:
    return dict(total_attempts=0, total_success=0, total_fallbacks=0, consecutive_failures=0,
                last_status="未调用", last_error="", last_updated_at="")


class TranslationResult(BaseModel):
    text: str
    degraded: bool = False
    attempts: int = 0
    error: str = ""
    model: str = ""
    generated_at: str = ""


class NormalizedEvent(BaseModel):
    dedup_key: str
    kind: str
    text: str
    at: str = ""
    url: str = ""
    tweet_id: str = ""
    title: str = ""
    author: str = ""
    limit_change: str = ""
    rollout: str = ""
    sources: list[str] = Field(default_factory=list)
    seen_at: str = ""
    translation: TranslationResult | None = None
    models: list[str] = Field(default_factory=list)
    plans: list[str] = Field(default_factory=list)
    verification: Any = None

    def enrich(self, other: "NormalizedEvent") -> None:
        for name in ("at", "url", "tweet_id", "title", "author", "limit_change", "rollout", "verification"):
            if not getattr(self, name) and getattr(other, name):
                setattr(self, name, getattr(other, name))
        for name in ("models", "plans", "sources"):
            values = getattr(self, name)
            values.extend(item for item in getattr(other, name) if item not in values)


class SourceStatus(BaseModel):
    endpoint: str
    source_name: str = ""
    ok: bool
    error: str = ""
    checked_at: str = ""
    last_success_at: str = ""
    latency_ms: int = 0
    event_count: int = 0
    meta: dict[str, Any] = Field(default_factory=dict)


class Subscription(BaseModel):
    stream_id: str
    platform: str = "qq"
    user_id: str = ""
    group_id: str = ""
    enabled: bool = True
    label: str = ""
    chat_type: str = ""
    event_types: list[str] = Field(default_factory=lambda: list(TYPES))


class TimerItem(BaseModel):
    timer_id: str
    target: Subscription
    due_at: int
    status: str = "pending"
    label: str = ""
    source_text: str = ""
    repeat_daily: bool = False
    created_at: int = 0
    last_error: str = ""


class PendingDelivery(BaseModel):
    key: str = Field(min_length=1, pattern=r"\S")
    stream_id: str = Field(min_length=1, pattern=r"\S")
    retries: int = Field(default=0, ge=0, strict=True)
    next_at: float = Field(default=0, ge=0, allow_inf_nan=False, strict=True)


class PluginState(BaseModel):
    baselined_endpoints: list[str] = Field(default_factory=list)
    seen_keys: list[str] = Field(default_factory=list)
    queued_events: dict[str, NormalizedEvent] = Field(default_factory=dict)
    baseline_complete: bool = False
    events: dict[str, NormalizedEvent] = Field(default_factory=dict)
    sources: dict[str, SourceStatus] = Field(default_factory=dict)
    subscriptions: dict[str, Subscription] = Field(default_factory=dict)
    timers: dict[str, TimerItem] = Field(default_factory=dict)
    stats: dict[str, Any] = Field(default_factory=dict)
    service_status: dict[str, Any] = Field(default_factory=dict)
    pending_promises: list[str] = Field(default_factory=list)
    translator_status: dict[str, Any] = Field(default_factory=translation_stats)
    pending_deliveries: list[PendingDelivery] = Field(default_factory=list)

    @field_validator("pending_deliveries", mode="before")
    @classmethod
    def valid_deliveries(cls, entries):
        valid = {}
        for entry in entries if isinstance(entries, list) else []:
            try:
                item = PendingDelivery.model_validate(entry)
            except ValidationError:
                continue
            valid.setdefault((item.key, item.stream_id), item)
        return list(valid.values())

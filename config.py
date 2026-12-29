from maibot_sdk import Field, PluginConfigBase
from pydantic import ValidationInfo, field_validator

if __package__:
    from .agy_reset_core.sources import valid_http_url
else:
    from agy_reset_core.sources import valid_http_url


class PluginSettings(PluginConfigBase):
    """控制插件开关和配置版本。"""

    __ui_label__ = "基础设置"
    __ui_order__ = 0

    enabled: bool = Field(
        default=True, description="关闭后停止监控、提醒和聊天指令。",
        json_schema_extra={"label": "启用插件"},
    )
    config_version: str = Field(
        default="1.0.0", description="由插件维护，请勿手动修改。",
        json_schema_extra={"label": "配置版本", "disabled": True},
    )


class MonitorSettings(PluginConfigBase):
    """设置公告来源、请求预算和首次启动行为。"""

    __ui_label__ = "监控源与轮询"
    __ui_order__ = 1

    geminireset_enabled: bool = Field(
        default=True, description="同时读取主站状态和历史事件。",
        json_schema_extra={"label": "监控主站"},
    )
    antigravityreset_enabled: bool = Field(
        default=True, description="读取备站公告，和主站按推文编号去重。",
        json_schema_extra={"label": "监控备站"},
    )
    geminireset_status_url: str = Field(
        default="https://geminireset.com/api/v1/status.json", description="填写可信的完整网络接口地址。",
        json_schema_extra={"label": "主站状态地址"},
    )
    geminireset_resets_url: str = Field(
        default="https://geminireset.com/api/v1/resets.json", description="填写可信的完整网络接口地址。",
        json_schema_extra={"label": "主站历史地址"},
    )
    antigravityreset_url: str = Field(
        default="https://antigravityreset.org/api/reset-monitor", description="填写可信的完整网络接口地址。",
        json_schema_extra={"label": "备站公告地址"},
    )
    proxy_url: str = Field(
        default="", description="仅用于监控请求，留空表示直连。",
        json_schema_extra={"label": "代理地址"},
    )
    interval_seconds: int = Field(
        default=600, ge=30, le=86400, description="两轮监控之间的等待时间。",
        json_schema_extra={"label": "轮询间隔（秒）"},
    )
    timeout_seconds: int = Field(
        default=10, ge=1, le=60, description="分别限制每个接口的等待时间。",
        json_schema_extra={"label": "请求超时（秒）"},
    )
    max_response_bytes: int = Field(
        default=2 * 1024 * 1024, ge=65536, le=10 * 1024 * 1024,
        description="限制每次请求的响应体积，声明长度或实际读取量超限时停止读取，不建档。",
        json_schema_extra={"label": "单次响应体积上限（字节）"},
    )
    silent_baseline_on_first_run: bool = Field(
        default=True, description="各接口首次成功时仅记录已有事件，不补发历史公告。",
        json_schema_extra={"label": "首次静默建档"},
    )

    @field_validator("geminireset_status_url", "geminireset_resets_url", "antigravityreset_url", "proxy_url")
    @classmethod
    def validate_url(cls, value: str, info: ValidationInfo) -> str:
        if info.field_name == "proxy_url" and value == "":
            return value
        if not valid_http_url(value):
            raise ValueError("请填写含有效主机名的 HTTP 或 HTTPS 地址，不得包含空白或控制字符。")
        return value


class TranslationSettings(PluginConfigBase):
    """翻译英文公告，连续两次失败立即直发原文。"""

    __ui_label__ = "智能翻译与降级"
    __ui_order__ = 2

    enabled: bool = Field(
        default=True, description="关闭时不调用模型，直接使用原文。",
        json_schema_extra={"label": "启用智能翻译"},
    )
    model_name: str = Field(
        default="", description="留空按模型任务名路由，否则直接使用指定模型。",
        json_schema_extra={"label": "指定模型"},
    )
    include_original_text: bool = Field(
        default=True, description="在译文下方附上英文原帖摘录。",
        json_schema_extra={"label": "附原帖摘录"},
    )
    task_name: str = Field(
        default="utils", min_length=1, description="填写主程序已配置的模型任务名。",
        json_schema_extra={"label": "模型任务名"},
    )
    timeout_seconds: int = Field(
        default=15, ge=1, le=60, description="首次失败只重试一次，每次单独计时。",
        json_schema_extra={"label": "单次翻译超时（秒）"},
    )


class NotificationSettings(PluginConfigBase):
    """设置公告推送与本地时间免打扰时段。"""

    __ui_label__ = "推送与免打扰"
    __ui_order__ = 3

    enabled: bool = Field(
        default=True, description="仅向已订阅的会话发送公告。",
        json_schema_extra={"label": "允许订阅推送"},
    )
    default_event_types: list[str] = Field(
        default=["reset", "promise", "limit", "incident"], description="依次为重置、预告、规则变更与服务故障。",
        json_schema_extra={"label": "默认事件类型"},
    )
    max_delivery_retries: int = Field(
        default=3, ge=0, le=20, description="首次发送失败后的重试次数，零表示不重试。",
        json_schema_extra={"label": "最多补发次数"},
    )
    retry_backoff_seconds: int = Field(
        default=60, ge=1, le=86400, description="每次重试等待时间按次数递增。",
        json_schema_extra={"label": "重试基础间隔（秒）"},
    )
    quiet_start_hour: int = Field(
        default=0, ge=0, le=23, description="按主机当地时间计算，与结束小时相同时关闭。",
        json_schema_extra={"label": "免打扰开始小时"},
    )
    quiet_end_hour: int = Field(
        default=0, ge=0, le=23, description="结束小时不在免打扰时段内，支持跨天。",
        json_schema_extra={"label": "免打扰结束小时"},
    )


class TimerSettings(PluginConfigBase):
    """设置独立于公告的个人提醒。"""

    __ui_label__ = "个人倒计时提醒"
    __ui_order__ = 4

    enabled: bool = Field(
        default=True, description="允许创建个人到期提醒。",
        json_schema_extra={"label": "启用倒计时"},
    )
    max_per_user: int = Field(
        default=5, ge=1, le=100, description="限制每位用户同时有效的倒计时数量。",
        json_schema_extra={"label": "每人提醒上限"},
    )
    prefer_private_delivery: bool = Field(
        default=True, description="私聊不可用时退回原群。",
        json_schema_extra={"label": "优先私聊提醒"},
    )
    check_interval_seconds: int = Field(
        default=15, ge=1, le=3600, description="定期检查到期倒计时与待补发公告。",
        json_schema_extra={"label": "提醒检查间隔（秒）"},
    )
    mention_in_group: bool = Field(
        default=True, description="群内到期提醒时使用平台提及消息。",
        json_schema_extra={"label": "群内提及本人"},
    )


class CommandSettings(PluginConfigBase):
    """设置聊天指令和群订阅管理权限。"""

    __ui_label__ = "指令与权限"
    __ui_order__ = 5

    enabled: bool = Field(
        default=True, description="同时控制中文指令及英文别名。",
        json_schema_extra={"label": "启用聊天指令"},
    )
    allow_group_sub_by_anyone: bool = Field(
        default=False, description="默认关闭；仅当管理员名单为空且部署方主动开启时，才允许普通群成员管理群订阅。",
        json_schema_extra={"label": "允许群成员管理订阅"},
    )
    admin_ids: list[str] = Field(
        default_factory=list, description="填写允许管理群订阅和在聊天中手动刷新的用户编号。名单为空时禁止聊天手动刷新。",
        json_schema_extra={"label": "管理员名单"},
    )
    refresh_cooldown_seconds: int = Field(
        default=60, ge=0, le=3600, description="所有管理员和会话共用聊天手动刷新冷却时间，设为零关闭冷却，不影响管理页面。",
        json_schema_extra={"label": "手动刷新冷却（秒）"},
    )


class AgyResetConfig(PluginConfigBase):
    """额度提醒助手的完整配置。"""

    __ui_label__ = "额度提醒助手"
    __ui_order__ = 0

    plugin: PluginSettings = Field(
        default_factory=PluginSettings, description="控制插件开关和配置版本。",
        json_schema_extra={"label": "基础设置"},
    )
    monitor: MonitorSettings = Field(
        default_factory=MonitorSettings, description="设置公告来源、请求预算和首次启动行为。",
        json_schema_extra={"label": "监控源与轮询"},
    )
    ai_translation: TranslationSettings = Field(
        default_factory=TranslationSettings, description="翻译英文公告，连续两次失败立即直发原文。",
        json_schema_extra={"label": "智能翻译与降级"},
    )
    notification: NotificationSettings = Field(
        default_factory=NotificationSettings, description="设置公告推送与本地时间免打扰时段。",
        json_schema_extra={"label": "推送与免打扰"},
    )
    timer: TimerSettings = Field(
        default_factory=TimerSettings, description="设置独立于公告的个人提醒。",
        json_schema_extra={"label": "个人倒计时提醒"},
    )
    commands: CommandSettings = Field(
        default_factory=CommandSettings, description="设置聊天指令和群订阅管理权限。",
        json_schema_extra={"label": "指令与权限"},
    )

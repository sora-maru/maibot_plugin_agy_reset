import time
from datetime import datetime

from .models import TYPES, Subscription
from .service import ResetService, event_types
from .sources import event_time
from .translator import BEIJING, display_time


def component_field(component, key):
    if isinstance(component, dict):
        data = component.get("data")
        if isinstance(data, dict):
            return data.get(key, component.get(key))
        if key == "text" and isinstance(data, str):
            return data
        return component.get(key)
    return getattr(component, key, None)


def mentioned_command(message: dict) -> str:
    text = message.get("processed_plain_text")
    if not isinstance(text, str):
        return ""
    text = text.strip()
    if not text.startswith("@"):
        return ""
    raw = message.get("raw_message")
    if isinstance(raw, dict):
        raw = raw.get("components")
    components = getattr(raw, "components", raw)
    if not isinstance(components, (list, tuple)):
        components = ()
    account_id = message.get("account_id")
    confirmed = message.get("is_at") is True or message.get("is_mentioned") is True
    leading = True
    stripped = False
    for component in components:
        kind = component_field(component, "type") or type(component).__name__
        content = component_field(component, "text")
        if kind in ("text", "TextComponent") and isinstance(content, str) and not content.strip():
            continue
        if kind in ("at", "AtComponent"):
            if not leading or not text.startswith("@"):
                return ""
            target = component_field(component, "target_user_id")
            if account_id not in (None, ""):
                confirmed = target is not None and str(target) == str(account_id)
            if not confirmed:
                return ""
            name = component_field(component, "target_user_cardname") or component_field(component, "target_user_nickname")
            prefix = f"@{name}" if name else text.split(maxsplit=1)[0]
            remainder = text[len(prefix):]
            if len(prefix) < 2 or not text.startswith(prefix) or not remainder or not remainder[0].isspace():
                return ""
            text = remainder.lstrip()
            stripped = True
            continue
        if stripped:
            break
        leading = False
    if stripped:
        return text
    parts = text.split(maxsplit=1)
    return parts[1] if confirmed and len(parts) == 2 and len(parts[0]) > 1 else ""


def target_from(stream: str, context: dict) -> Subscription:
    message = context.get("message") or {}
    info = message.get("message_info") or {}
    layers = (context, message, info)

    def lookup(name):
        for layer in layers:
            nested = layer.get(name.replace("_id", "_info"))
            value = layer.get(name) or (nested.get(name) if isinstance(nested, dict) else None)
            if value:
                return str(value).strip()
        return ""

    group = lookup("group_id")
    is_group = group or any(layer.get("is_group_session") or layer.get("chat_type") == "group" for layer in layers)
    return Subscription(stream_id=stream, user_id=lookup("user_id"), group_id=group,
                        platform=lookup("platform") or "qq", chat_type="group" if is_group else "private")


def ordered(state):
    return sorted(state.events.values(), key=event_time, reverse=True)


def overview(service: ResetService) -> str:
    state = service.state
    latest = next((item for item in ordered(state) if item.kind == "reset"), None)
    last = display_time(latest) if latest else "暂无记录"
    if latest and event_time(latest):
        hours = max(0, int((time.time() - event_time(latest)) / 3600))
        last += f"（距今 {hours // 24} 天 {hours % 24} 小时）"
    stats = state.stats
    lines = ["Antigravity · 最近重置：" + last,
             f"总次数 {stats.get('resets', '—')}；平均 {stats.get('average_gap_days', '—')} 天；"
             f"中位 {stats.get('median_gap_days', '—')} 天；近30天 {stats.get('resets_last_30_days', '—')} 次；"
             f"近90天 {stats.get('resets_last_90_days', '—')} 次"]
    promises = [item.text[:160] for key in state.pending_promises if (item := service._event(key))]
    lines.append("官方预告：" + ("；".join(promises) or "暂无"))
    for key, name in (("status", "geminireset.com 状态"), ("resets", "主站历史"), ("monitor", "antigravityreset.org")):
        status = state.sources.get(key)
        enabled = service.settings.monitor.antigravityreset_enabled if key == "monitor" else service.settings.monitor.geminireset_enabled
        health = ("正常" if status.ok else "失败 " + status.error) if status else "待检查"
        lines.append(f"{name}：{health if enabled else '关闭'}")
    google = state.service_status
    healthy = google.get("ok")
    health = "正常" if healthy is True else "异常" if healthy is False else "未知"
    lines.append(f"Google AI 服务：{health}；活跃故障：{google.get('active_incidents') or '无'}")
    stats = state.translator_status
    health = stats['last_status'] if service.settings.ai_translation.enabled else '已关闭'
    lines.append(f"AI 翻译：{health}；成功 {stats['total_success']}，降级 {stats['total_fallbacks']}")
    return "\n".join(lines)


def timer_line(timer) -> str:
    try:
        at = datetime.fromtimestamp(timer.due_at, BEIJING).strftime("%Y-%m-%d %H:%M 北京时间")
    except (ValueError, TypeError, OverflowError, OSError):
        at = "到期时间无效"
    return f"{timer.timer_id} · {at} {timer.label} {'每日' if timer.repeat_daily else ''}".strip()


def report_text(report: dict) -> str:
    total, success = report["endpoints"], report["successes"]
    if not total:
        return "无启用监控源，请检查配置。"
    outcome = "全部失败" if not report["ok"] else "全部成功" if success == total else "部分成功"
    note = f"其中 {report['silent_count']} 个接口静默建档。" if report.get("silent_count") else ""
    return f"拉取{outcome}（{success}/{total}），新增 {report['new_count']} 条。{note}"


async def execute(service: ResetService, name: str, stream: str, context: dict) -> str:
    target = target_from(stream, context)
    groups = context.get("matched_groups") or {}
    args = (groups.get("args") or context.get("args") or "").strip()
    parts = args.split()
    option = parts[0].lower() if parts else ""
    if name == "agy":
        if option in ("history", "历史"):
            count = min(30, max(1, int(parts[1]))) if len(parts) > 1 and parts[1].isdecimal() else 5
            return "\n".join(f"【{TYPES[item.kind]}】{display_time(item)} {(item.title or item.text)[:100]} {item.url}"
                             for item in ordered(service.state)[:count]) or "暂无历史公告。"
        if option in ("check", "刷新"):
            report = await service.refresh_from_chat(target.user_id)
            return report_text(report)
        return overview(service)
    if name in ("agy_sub", "agy_unsub"):
        rules = service.settings.commands
        if target.chat_type == "group":
            if rules.admin_ids:
                if not target.user_id or target.user_id not in rules.admin_ids:
                    raise ValueError("无权管理群订阅，仅管理员名单中的用户可操作。")
            elif not rules.allow_group_sub_by_anyone:
                raise ValueError("无权管理群订阅。请在配置中填写管理员名单，或开启「允许群成员管理订阅」。")
        if name == "agy_unsub":
            service.unsubscribe(stream)
            await service.flush()
            return "已退订当前会话。"
        target.event_types = event_types(args, service.settings.notification.default_event_types)
        service.subscribe(target)
        await service.flush()
        return "已订阅：" + "、".join(TYPES[kind] for kind in target.event_types)
    if not target.user_id:
        raise ValueError("无法识别当前用户。")
    if option in ("list", "列表"):
        items = sorted(service.timers_for(target), key=lambda item: item.due_at)
        return "\n".join(timer_line(item) for item in items) or "暂无有效倒计时。"
    if option in ("del", "取消"):
        if len(parts) != 2:
            raise ValueError("用法：/额度提醒 取消 编号")
        service.cancel_timer(parts[1], target)
        await service.flush()
        return "已取消倒计时。"
    timer = service.set_timer(target, args)
    await service.flush()
    return "已创建倒计时：" + timer_line(timer)

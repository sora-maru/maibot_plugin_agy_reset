# Antigravity 额度重置与状态提醒助手

监控 geminireset.com 与 antigravityreset.org 的公开公告，支持会话订阅、中文翻译、服务故障通知和个人倒计时。插件不登录账号，也不替用户重置额度。实际到账请查看 Settings → Usage 或 `/usage`。

## 安装

将 ZIP 解压到 MaiBot 的 `plugins/` 下，确认 `plugins/maibot_plugin_agy_reset/_manifest.json` 存在。版本范围：Host 1.4.8–1.5.99，SDK 2.23.0–2.24.99。在插件运行环境安装 `aiohttp>=3.9,<4` 后重启。首次成功只建档，不补发历史。

## 命令

| 命令 | 别名或示例 | 作用 |
|---|---|---|
| /agy | /反重力、/额度重置、/agy状态、/额度状态 | 最近重置、历史间隔、预告、来源、服务与翻译状态 |
| /agy history 5 | /反重力 历史 5 | 最近事件，默认 5 条，最多 30 条 |
| /agy check | /反重力 刷新 | 立即拉取，发现新事件会实际通知 |
| /agy_sub reset promise | /订阅反重力、/订阅重置、/订阅额度 | 订阅或替换当前会话的事件类型；可填「全部」 |
| /agy_unsub | /退订反重力、/取消订阅重置、/取消订阅额度 | 退订当前会话 |
| /agy_timer 4h30m 工作 | /反重力倒计时、/额度提醒、/额度倒计时 | 新增个人倒计时，可附备注 |
| /agy_timer list | /额度提醒 列表 | 本平台本人有效提醒 |
| /agy_timer del 编号 | /额度提醒 取消 编号 | 取消本人的等待中提醒 |

倒计时可粘贴 `Quota resets in 3 hours 15 minutes`、`将于 4小时12分钟 后重置`、`Reset at 6:30 PM`、`下次重置时间：2027-12-29 20:00`，也支持 `1天半`。按北京时间解析，未写日期且已过的时刻顺延至明天。默认每人最多 5 个，约每 15 秒检查；群内创建时优先私聊，失败会回原群提及本人，请勿在备注填写隐私信息。

## 推送与权限

默认每 600 秒拉取一次，订阅默认包含 `reset` 重置、`promise` 预告、`limit` 规则变化、`incident` 服务故障。群管理员名单为空时默认所有成员可管理群订阅；可关闭此权限，或填写名单后仅允许名单成员管理。私聊订阅只影响当前会话。

翻译默认使用 `utils` 任务，也可指定模型名。每次最多 15 秒，失败只重试一次，连续两次失败立即直发原文。免打扰按主机当地整点计算，起止相同表示关闭；期间公告延后发送，不影响倒计时。单目标发送失败默认再尝试 3 次，分别等待 60、120、180 秒后在下一次检查补发。

## WebUI

侧栏「额度提醒」查看来源、服务与翻译状态。立即拉取会触发真实通知；测试翻译使用示例公告，不投递，但会计入统计。最新事件、订阅管理和个人倒计时均可搜索、筛选、刷新。新建时可读取平台会话（已填群号时只查该群）或手填会话编号，群提醒须填群号和用户编号。订阅支持启停与类型编辑；等待中的提醒可编辑时间、备注和每日重复，时间留空保留到期点。删除需二次确认。

<details><summary>排障与开发验证</summary>

- 无通知：检查插件与推送开关、订阅类型、首次建档、免打扰及来源检查时间。代理仅作用于公告请求，地址只填写可信接口。
- 翻译降级：检查任务名、指定模型、超时与管理页最近错误。独立打开网页没有 Host 桥接。
- 数据位于 Host 分配的插件数据目录 `state.json`，备份前先停用插件。不要公开其中的会话、用户编号或备注。
- 测试环境：Python 3.13、pytest、aiohttp、pydantic 2、msgpack、packaging。设置 `MAIBOT_PLUGIN_SDK_PATH` 和 `PYTHONPATH` 指向 SDK 根目录。复用外部依赖时追加到 `PYTHONPATH`，并用 `MAIBOT_TEST_DEPS` 指明依赖目录供隔离子进程使用。
- 运行 `python -m pytest tests -q`、`python tools/check_host_contract.py --host <Host根目录>`、`python tools/check_host_loader.py --host-root <Host根目录> --sdk-root <SDK根目录>`。干净仓库执行 `python tools/package_plugin.py --git <Git绝对路径>`，输出到 `dist/`。

</details>

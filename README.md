# Antigravity 额度重置与状态提醒助手

**0.1.0 · 阶段 1 只读预览**：可加载、查看配置和使用命令提示。尚不自动联网、翻译、登记订阅或发送提醒。

## 安装

使用 MaiBot 1.4.8–1.5.99 和 SDK 2.23.0–2.24.99。将安装包解压到 `plugins/`，确认 `plugins/maibot_plugin_agy_reset/_manifest.json` 存在。在插件运行环境安装 `aiohttp>=3.9,<4`，重启后打开插件配置。

## 命令

| 中文指令 | 英文指令 | 预览行为 |
| --- | --- | --- |
| /额度状态 | /agy | 查看当前监控说明 |
| /订阅额度 | /agy_sub | 提示尚未开放 |
| /取消订阅额度 | /agy_unsub | 提示尚未开放 |
| /额度倒计时 30分钟 | /agy_timer 30m | 查看倒计时用法 |

## 推送通知

计划合并 geminireset.com 和 antigravityreset.org 的公告，首次成功静默建档，后续按推文编号去重。翻译连续两次失败即直发原文。公告不保证个人到账，请查看 Settings → Usage 或 `/usage`。

## WebUI

在侧栏打开「额度提醒」，可查看来源开关和轮询配置。刷新只读取插件状态，不向上游发请求。订阅及倒计时管理将在下一阶段开放。

<details>
<summary>排障与开发验证</summary>

- 看不到页面：检查插件目录层级、Host 自定义页面支持以及 `webui/index.html` 是否存在。独立打开网页没有 Host 桥接。
- 命令无响应：确认插件与聊天指令开关均已开启。预览版不会真正创建提醒。
- 测试使用 Python 3.13，安装 pytest、aiohttp、pydantic 2、msgpack 和 packaging。将 `MAIBOT_PLUGIN_SDK_PATH` 与 `PYTHONPATH` 指向目标 SDK 根目录。若复用外部依赖目录，将其追加到 `PYTHONPATH` 并单独设置 `MAIBOT_TEST_DEPS` 供隔离加载器使用。
- 运行 `python -m pytest tests/test_smoke.py -q`、`python tools/check_host_contract.py --host <Host根目录>` 和 `python tools/check_host_loader.py --host-root <Host根目录> --sdk-root <SDK根目录>`。在干净的已提交仓库运行 `python tools/package_plugin.py --git <Git绝对路径>`，安装包与校验值写入 `dist/`。

</details>

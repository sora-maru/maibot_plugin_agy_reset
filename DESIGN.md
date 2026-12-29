# Antigravity 额度重置与状态提醒助手设计

## 边界

0.1.0 是可加载、可检查的阶段 1 骨架。命令只回复状态或使用说明，管理页只读，变更接口明确返回未启用。提供模型、存储、解析、单飞翻译与单轮调度原语；不在加载时联网、写入订阅或启动推送。下文描述完整运行契约，自动循环、权限落地、真实投递和完整管理交互留给阶段 2。公开公告不代表个人到账，不采集账号、令牌和个人额度。

## 上游响应（按提供的实测结构）

### 1A · https://geminireset.com/api/v1/status.json

- 顶层：`product, generated_at, docs_url, disclaimer, reset_last_24h, last_reset, pending_promises, stats, monitor, service_status`。
- `stats`：`resets, average_gap_days, median_gap_days, longest_gap_days, resets_last_30_days, resets_last_90_days, first_reset`。
- `monitor`：`last_run, last_success, ok`；`service_status`：`ok, active_incidents, checked_at`。区分监控器健康度和实际服务故障；每个可识别的活动故障归为 `incident`。
- `last_reset`：`id, kind ("reset"), kind_label, posted_at, title, summary, models (list), plans, trigger, review, number, days_since_previous_reset, limit_change, rollout, fulfills, fulfilled_by, page, source, related, days_ago`。其中 `source: {id, author, url, posted_at, text}`。原帖优先用 source.text，缺失时退回摘要或标题；时间优先使用原帖时间。

### 1B · https://geminireset.com/api/v1/resets.json

顶层 `total, data`。data 是事件数组，覆盖 `kind` 为 `"reset"`（重置）、`"limit"`（规则变更）、`"promise"`（承诺，非到账）的记录，均带 X 推文 ID `source.id`。每轮同时拉取 status.json 与 resets.json，独立超时、互相容错；只看最近重置会漏掉 limit，只看历史会漏掉 service_status.active_incidents。不可用失败响应清空已有状态。

### 2 · https://antigravityreset.org/api/reset-monitor

- `monitor: {status, source, lastSuccessfulAt}`，`webhook: {status, lastDeliveryAt}`，`classifier: {model, status}`。
- `events: [{id, at, text, kind ("announced" 等), models, url, verification?}]`。按 UTF-8 显式解码原始字节后解析 JSON，避免响应缺 charset 时 emoji 乱码。保留原分类及可选核验信息，不能把 announced 无条件解释为已到账。
- `event.id`（例如 `"2137657618319728735"`）和 geminireset.com 的 `source.id` 一致。编号始终按字符串处理，避免浏览器数值精度损失。

## 谁先发现谁触发

1. 每轮并发请求两个站点的三个端点，使用 `asyncio.as_completed` 按完成顺序处理，不等慢源。每个端点分别记录 SourceStatus，结构异常与网络错误均不计为成功。手动刷新和定时轮询共用单轮锁。
2. 从原帖 ID 或 X 状态链接提取数字，得到 `x:<tweet_id>`。无推文 ID 时用 `<kind>:<stable_id_or_hash>`，优先稳定事件编号，否则对规范化的类型、开始时间与标题等稳定字段算 SHA-256，排除抓取时间、排序、动态状态。
3. 去重锁内按 dedup_key 原子认领新事件、记录目标快照与待发送标志；锁外立即调度通知任务。后到的同键记录只补全缺失的模型、套餐、链接等元数据，绝不二次推送。网络、模型、投递不占去重锁。事件间独立，单个目标失败不取消其他目标。
4. `silent_baseline_on_first_run=True` 时整轮使用同一静默快照，所有成功端点的历史仅入库；至少一个端点成功并持久化后才完成基线。首轮全失败不标记完成，下轮继续静默。关闭时首轮新事件照常触发。
5. PluginState 在插件私有 data/state.json 保存基线、事件、订阅与倒计时。单写者在同目录临时文件写入 UTF-8 JSON，刷新并原子替换；读坏文件报错而不覆盖。阶段 2 持久化每目标投递进度，重启恢复未完成任务；远端成功但本地未落盘的崩溃窗口不承诺跨进程恰好一次。

## 翻译与降级状态机

- 未启用翻译 → 直接原文。否则按 dedup_key 在内存登记共享 Task；在途或已完成（含降级）直接复用，所有目标共用同一结果。等待者用 shield 隔离取消；卸载主动取消并收回任务。缓存随去重窗口一起回收，不按目标调用模型。
- 新事件 → 尝试 1 → 有效中文则成功；超时、异常、空白或无效文本 → 立即尝试 2 → 成功或终态降级。调用 `ctx.llm.generate(...)`，逐次强制 `asyncio.wait_for(..., timeout=timeout_seconds)`。只翻译英文公告，引用内容不作为指令；另附 1～2 句影响范围和实际到账说明，提示查看 Settings → Usage / /usage。
- 连续 2 次失败立即直发英文原帖正文、事件时间、适用模型/套餐、X 链接与降级提示。缺失字段标为未说明，不臆测。无第三次尝试、退避、下轮等待或丢弃；不阻塞其他事件或倒计时。免打扰是独立用户策略，不因翻译失败额外延迟。

## 入口与权限

- plugin.py 支持 Host 包内相对导入和独立测试导入；加载建立服务，配置热更新只处理自身，卸载回收任务。send.text 用于回执和通知，群内提醒按需用 send.custom 提及本人。
- /agy 查询状态；/agy_sub 与 /agy_unsub 只操作当前会话，群内要求管理员名单，私聊只允许本人。/agy_timer 接受如 30m、2h、30分钟，按平台和用户限额，按 UTC 到期时间调度，与公告去重和免打扰独立。
- WebUI v2 自定义视口只通过 maibot.ready 后的 query/action 访问私有 API；按顺序请求，不使用原生弹窗。status、events、subscriptions、timers 查询概要与列表，streams 按全部、群聊、私聊使用对应的 chat.get_*_streams。refresh、subscribe、unsubscribe、add_timer、cancel_timer 是写操作；参数见 webui.json。按平台与用户或群号查流，必要时经授权 chat.open_session，不允许任意跨会话代发。二期再开放写操作和筛选编辑。

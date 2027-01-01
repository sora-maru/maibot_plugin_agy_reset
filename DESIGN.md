# Antigravity 额度重置与状态提醒助手设计

## 边界

版本 0.1.2。兼容范围为 Host 1.4.8–1.5.99、SDK 2.23.0–2.99.99，已核对 Host v1.5.1 + SDK v2.25.0。清单使用本地图标 `assets/icon.png`（320×320 PNG，最大 512 KiB），回退为 `refresh-cw`。

插件只读取公开公告，不登录账号，不查询或修改个人额度。公告与个人到账分开处理。生产环境通过 SDK 的 ctx.paths.data_dir 定位 state.json。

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
- `events: [{id, at, text, kind ("announced" 等), models, url, verification?}]`。按 UTF-8 显式解码原始字节后解析 JSON，避免响应缺 charset 时 emoji 乱码。保留可选核验信息，分类按下文映射，不能把 announced 无条件解释为已到账。
- `event.id`（例如 `"2137657618319728735"`）和 geminireset.com 的 `source.id` 一致。编号始终按字符串处理，避免浏览器数值精度损失。

## 并发、时间与去重

- 配置校验和请求前检查均要求三个端点和非空代理使用 HTTP 或 HTTPS、有合法主机且不含空白或控制字符。允许重定向，设置 max_redirects=3，并复核最终地址。先检查 Content-Length，再按 65536 字节分块读取，追加前核对累计字节数。max_response_bytes 默认 2 MiB，范围 64 KiB–10 MiB；任一超限即中止，端点标记失败，不解析、不建档。
- 启动即轮询，轮末等待 interval_seconds（默认 600，范围 30–86400）。三个地址与代理可配置，各请求独立超时（默认 10 秒）。两个站点分别开关。用 raw.decode("utf-8", errors="replace") 解析原始字节。记录各端点的检查时间、上次成功、延迟、条数、异常类型和上游元数据。失败不覆盖已保存的统计、预告及服务状态。
- 1A 读取最近重置、当前预告、字典或字符串故障；1B 读取全部历史。2 的 announced/reset/confirmed 映为 reset，promise/promised 映为 promise，limit/limit_change 映为 limit。逐条解析，字段类型错误、未知分类或无正文的记录跳过，计入 meta.skipped_records，不把纯编号当正文。事件时间用 ISO 字符串解析，无时区按 UTC，显示北京时间与 UTC；越界时保留原字符串，模板异常时仍发送原文、时间、链接与提示。
- 除故障外，按 source.id、15–22 位数字 event.id、X 或 Twitter 状态链接提取编号，统一为 `x:<tweet_id>`。其余采用 `<kind>:<stable_id_or_sha256[:12]>`，摘要输入为类型、时间与标题或正文。故障始终用 incident 前缀。
- 自动和手动轮询共用单轮锁。三个请求并发，asyncio.as_completed 按完成顺序消费；单个响应内按时间正序，跨端点不等待全局排序。去重锁内按 dedup_key 首次认领，登记事件和目标队列，立即调度；迟到的同键仅补充元数据和来源，不重发。seen_keys 保留最近 2000 个去重键，events 展示最近 100 条。超出展示窗口但仍待投递或属于当前预告的正文暂存于 queued_events，不因裁剪丢失待发内容。旧版状态从 events 初始化索引。超过去重窗口且已移出所有记录的事件再次出现时可能重新通知。
- silent_baseline_on_first_run=True 时，按 status、resets、monitor 分别建档，baselined_endpoints 持久化首次成功的端点。合法空列表可建档；全部记录解析失败视为请求失败，不建档。首次成功仅静默登记历史；同轮已建档端点也返回该新键时，即使静默端点先返回，也立即转为正常推送一次，不重复统计新增。静默认领集合仅在本轮有效。baseline_complete 只兼容表示曾有端点成功，不用于决定静默。旧版没有分端点标志时各端点重新静默建档。关闭静默可能推送全部历史。

## 翻译与投递

- 仅有匹配订阅且可投递时翻译。按 dedup_key 共享内存 Task，asyncio.shield 隔离等待者取消，结束回调按任务身份清除在途记录，取消正常传播，下一次调度可重新翻译。仅缓存正常完成的结果（含降级），最多 100 项，结果进入事件并持久化；多目标、退避补发和重启复用。关闭翻译时直接使用原文，尝试次数为零。
- ctx.llm.generate 指定 model_name 时不再传 task_name，否则按任务路由。每次 asyncio.wait_for 单独计时（默认 15 秒，1–60 秒）。要求字典、success 严格为真、response 为非空含中文字符串。超时、异常或校验失败仅立即重试一次；第二次失败不再等待、重试或丢弃，直接附原帖全文和降级提示。两次调用的等待预算独立于其它目标的发送。
- 成功提示模型翻译并用一至两句说明影响，默认附 360 字以内的英文摘录。统一模板包含类型、时间、模型、套餐、可用链接和 Settings → Usage / /usage 提示。translator_status 保存请求次数、成功和降级事件数、连续请求失败数、最近状态、错误类型与更新时间。
- 按启用状态与事件类型建立 PendingDelivery 强类型队列 pending_deliveries，加载时跳过损坏条目、合并重复目标。异常按条退避，调度失败不影响倒计时检查。每会话独立工作任务，按可发送队列顺序投递，失败不阻塞其他目标；发送结果按布尔值或详情字典的 sent 字段判定，已送达时的 post_delivery_errors 不触发重发。send.text 异常或失败时按基础间隔乘重试序号退避，超限记录警告并移除。免打扰按主机本地时间左闭右开，支持跨天，相等时关闭；每次倒计时检查一并唤醒可投递项。退订、停用或类型变更清除失配队列。推送总开关关闭时不为新增事件排队。

## 倒计时与权限

四组命令按 `agy_sub`、`agy_unsub`、`agy_timer`、`agy` 注册。所有中英文名称都写入要求前导斜杠的完整正则，只捕获参数。注册时 `aliases=[]`，避免 Host 在执行插件之前按别名前缀将普通聊天标为命令。

`chat.receive.after_process` 在命令匹配前检查前导提及。结构化提及存在且有机器人账号时，目标必须是机器人本人；指向其他人或仅在正文中提及均不改写。无法核对账号时须有宿主布尔标志 `is_at` 或 `is_mentioned` 明确为真。仅对本插件的完整命令，将 `@机器人 xxx` 和 `@机器人 /xxx` 统一为 `/xxx`，复制消息后只改展示正文。插件或聊天指令关闭时不改写。所有触发方式共用原有权限与冷却逻辑。

命令和别名见 README。聊天指令只管理当前会话订阅。私聊可自助订退；群内仅 commands.admin_ids 名单成员可修改，只有名单为空且显式开启 allow_group_sub_by_anyone（默认关闭）时才放行普通群成员。个人提醒按平台和用户检查所有权与数量，聊天取消保留 cancelled 记录，管理台可删除非发送中记录。

聊天手动刷新及其别名要求用户编号在 commands.admin_ids 中，空名单一律拒绝。服务在独立协程锁内用 time.monotonic() 检查并登记发起时间，全部会话与管理员共用 refresh_cooldown_seconds（默认 60 秒，范围 0–3600，零关闭冷却）。拒绝时不轮询、不写盘；通过后在锁外轮询，失败也计入冷却。私有接口 agy_web_refresh 与定时轮询不检查也不占用聊天冷却。

相对时长支持中英文天、小时、分钟组合及天半，也可用 and 或逗号连接。绝对时刻支持二十四小时制、AM/PM、可选日期与 ISO 时间。默认 UTC+8，显式 Z、UTC 或数字偏移按对应时区解析；时长与时刻混用、多个时刻或未知时区报错。保存 Unix 秒和原始文本。默认每 15 秒认领 pending → sending 并落盘；私聊来源直接发，群来源默认先查用户私聊流，缺失则 open_session，失败回原群用 send.custom 提及后发送文字。单次终态 sent 或 failed；每日重复按 86400 秒步长推进至下一未来时刻，回到 pending，保留最后错误。倒计时独立于公告免打扰。按到期时间保留最近 100 条终态记录，不裁剪等待和发送中的提醒。

## 生命周期与管理台

命令处理与发送回执共用一个在途操作，禁用或卸载时一并取消并等待退出。倒计时接受括号标记的 UTC、Z 和数字时差，拒绝未知时区、超过十年或系统无法显示的到期时间。

上游嵌套元数据最多保留六层，每个容器最多一百项，字符串最多 2048 字符；服务状态仅保留布尔值或未知、检查时间和有效故障摘要。列表分页同时限制字节数和元素数（含外层最多 8000 个节点）。后台操作取消后返回“任务已取消”，不再轮询已结束的任务。

on_load 创建会话和两条循环；自身配置更新时停止任务、关闭会话并按新配置重启，关闭时先封锁业务入口并切换运行代次，取消并等待后台任务和在途手动轮询，最后回收翻译、网络会话并保存。单写者合并待保存变更，快照在工作线程同目录临时文件写入、刷新、原子替换；每次提交快照前递增序号，StateStore 通过线程锁串行写入，跳过不高于最近成功序号的旧快照。即使 Host 取消协程而线程仍运行，也不能覆盖后续关闭快照。写入失败保留待重试标记。命令与管理台的订阅、倒计时变更在落盘后才回执成功；轮询结束、到期认领、提醒完成与关闭同样等待写入，坏文件不静默覆盖。启动恢复队列和中断的 sending 提醒。远端成功而本地未落盘的崩溃窗口可能重复投递，不承诺跨进程恰好一次。

WebUI v2 custom/viewport 通过 maibot.ready 后的单队列桥接访问 12 个私有 API，过期列表结果按代次丢弃。status、events、subscriptions、timers、streams 提供状态与列表。subscribe 按会话编号新增或替换，unsubscribe 删除，add_timer、edit_timer、cancel_timer 管理提醒。refresh 走真实轮询；test_translation 仅使用示例、不推送。拉取反馈区分无启用源、全部失败、部分成功与全部成功。耗时操作超过 5 秒返回 pending 与唯一 job_id，再按编号从 status.jobs 查询，避开 Host 10 秒调用上限。最多保留 16 条，后台 150 秒超时，页面最多等待约 160 秒，创建 180 秒后按访问清理。列表按 offset 和 next_offset 串行分批读取，每页按约 128 KiB 预算裁剪，管理台预览不改变持久化或投递正文。管理台依赖 Host 管理权限，参数详见 webui.json。确认使用 dialog，内容通过文本节点渲染。

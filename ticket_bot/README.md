# 飞书工单首响观察工具

当前版本只处理本地脱敏快照。它不会登录飞书、读写群聊、创建远程任务、连接业务数据库或调用外部 AI。配置中 `dry_run` 只能为 `true`。预览状态不能作为已经完成 SLA 的证据。

## 1. 本地演示

在资源管理器中双击 `scripts\demo_ticket_bot.bat`，或者在工程根目录运行以下命令。

```bat
.venv\python.exe -B -X utf8 -m ticket_bot --demo
```

[演示数据](demo.jsonl) 全为合成样例。每次演示使用内存状态库，9 条快照覆盖等待、引导、重复、处理中、普通群、兜底、本人回复和下班时段。时间取自每行快照，无需真的等待 3 分钟。

## 2. 回放脱敏数据

用本机已忽略的 `.ticket_bot/` 目录保管脱敏样本和完整本地配置。可复制 [config.yaml](config.yaml) 为 `.ticket_bot/ticket_bot.local.yaml`，替换派单台显示名和经过核验的稳定发送人 ID。演示始终使用仓库内的合成名称。回放优先读取本地配置。

```bat
.venv\python.exe -B -X utf8 -m ticket_bot --replay .ticket_bot\sample.tickets.jsonl
.venv\python.exe -B -X utf8 -m ticket_bot --stats
```

输入为 UTF-8 JSONL，每行一条快照。以下为同一群的两次观察，示例采用仓库内的合成名称。

```jsonl
{"group_id":"example-1","group_name":"[待响应] 网关访问出现 502","first_sender":"示例派单台","first_message":"@你: 已接通人工服务","product":"AISIAM","assigned_at":"2026-12-16T09:00:00+08:00","observed_at":"2026-12-16T09:00:00+08:00","human_replied":false}
{"group_id":"example-1","group_name":"[待响应] 网关访问出现 502","first_sender":"示例派单台","first_message":"@你: 已接通人工服务","product":"AISIAM","assigned_at":"2026-12-16T09:00:00+08:00","observed_at":"2026-12-16T09:03:00+08:00","human_replied":false}
```

| 字段 | 约定 |
|---|---|
| `group_id` / `group_name` | 稳定群标识与当时的群名。标题须以 `[待响应]` 开头且含问题描述，工单号不要求出现在群名中。 |
| `ticket_id` | 可选。能从卡片获得时，每一行都传相同标识，用于跨群去重。 |
| `first_sender` / `first_sender_id` / `first_message` | 采集端确认的最初派单机器人及其首条消息。显示名和消息开头均须匹配。配置 ID 白名单后还会校验 ID。不要用任意群成员转发的文字代替派单消息。 |
| `assigned_at` / `observed_at` | 派单时刻和本次观察时刻，均须携带时区。工作时段按北京时间计算。 |
| `human_replied` | 本人是否已回复。到期时只有明确的 false 允许预览。缺失或 null 均保留待办并结束。 |
| `paused` | 暂停时只保留待办。默认 false。 |
| `product` / `description` | 可选的已核实产品枚举及脱敏补充描述。未知产品标记 confirm_product。 |

## 3. 行为与边界

- 从派单时刻起默认等待 180 秒。每条新快照驱动一次状态检查，只有首条记录时不会自行假定无人回复。首响须在派单后 600 秒内，且派单、到期和复核均在工作时段。默认周一至周五 09:00 至 18:00，结束时刻不含在内，可用 `days_off` 和 `extra_workdays` 配置调休。
- `[处理中]` 会按群 ID 取消等待，即使对应的较早待响应快照后到也无法再次触发。本人已回复、暂停、超时或工作时段以外均不生成首响。状态冲突时核查来源，避免扩大匹配条件。
- [引导手册](log_guidance_playbook.yaml) 按顺序选择首个命中模块。只输出预设摘要和引导话术，不拼接输入、链接或检索片段。无法分类时使用固定兜底。待办字段仅为本地预览。
- 本机知识库使用产品过滤、缓存向量和全文检索，缓存未命中时降级为 BM25。知识库不可用仍可生成本地指引。输出只保留 `kb_action`，不自动引用知识正文。待复核或禁用的知识不可引用。
- 回放状态存放于 `.ticket_bot/state.sqlite`，与 `kb.sqlite` 隔离。群号及工单号仅以本机随机密钥生成的 HMAC 摘要保存。统计字段包括日期、类别、状态和知识审核动作，不保存原始问题或群名。重复回放使用同一状态库，若要重新演示请使用 `--demo`。
- 快照中的显示名可被模仿，截图也不能证明稳定身份。后续接入实际采集前须核实机器人 ID、派单事件结构、群 ID 与本人发言来源。观察模式不提供真实发送开关。

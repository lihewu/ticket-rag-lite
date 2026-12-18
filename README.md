# 飞书工单观察工具 · 阶段一

当前只做 Dry-Run。数据来自合成示例或操作者选取的**已脱敏**本地 JSONL。不会登录飞书、监听真实群、发送消息、创建远程任务、上报知识反馈或访问外部 AI。预览不计入首响 SLA，仍须本人处理真实工单。

## 本机启动

项目解释器为 `D:\Code_Data\WorkProjects\Yaxin\feishu-ticket-bot\.venv\python.exe`。无需激活环境。打开 [本机知识台](http://127.0.0.1:8765/ui) 可检查知识库是否可用。KB 服务不可用时，观察工具保留本地引导和兜底。

- 双击 `start_tray.bat` 启动单实例观察托盘。双击托盘图标回放合成样例。右键可选「打开脱敏快照…」、暂停后续回放的首响预览、查看待打标/草稿/待复核数量、刷新、打开知识台或退出。关闭预览窗口保留托盘。暂停后回放的快照会按仅待办处理。
- 双击 `dry_run.bat` 在终端查看健康检查与 19 条合成快照的处理结果。快照自带时钟，无需等待三分钟。
- 在项目目录打开 PowerShell，可分别执行以下命令。

```powershell
.\.venv\python.exe -B -X utf8 main.py --check
.\.venv\python.exe -B -X utf8 main.py --demo
.\.venv\python.exe -B -X utf8 main.py --edge-demo
.\.venv\python.exe -B -X utf8 main.py --tray
.\.venv\python.exe -B -X utf8 main.py --replay .runtime\sample.tickets.jsonl
.\.venv\python.exe -B -X utf8 main.py --stats
.\.venv\python.exe -B -X utf8 -m pytest -q
```

`--edge-demo` 复用系统 Edge。Playwright 使用临时、离线、无登录态的页面，加载 [本地派单样本](samples/dispatch.html)。八张模拟卡片验证 DOM 提取、消息来源和人工优先，不代表真实飞书页面已经校准。没有下载 Playwright 浏览器。

## 回放及防误触

按 [JSONL 样例](samples/demo.jsonl) 构造一行一次观察的 UTF-8 文件。使用本地化名，切勿直接放入原始工单、登录信息、实际姓名或网络地址。自定义采集规则可把 `config.yaml` 复制为 `.runtime/config.local.yaml`，仅回放自选文件时加载。请保留 `dry_run: true`，当前程序拒绝加载发送、写入或外部 AI 开关。

| 字段 | 约定 |
|---|---|
| group_id、ticket_id | 稳定群标识和可选工单标识。多次观察使用一致的脱敏代号 |
| group_name | 以 [待响应] 开头，后面保留问题描述。[处理中] 会终止同群等待 |
| first_sender、first_sender_id、first_message | 首条派单消息须同时通过显示名、稳定来源 ID 和文案校验。示例名称及 ID 只用于演示 |
| assigned_at、observed_at | 带时区的 ISO 8601 时间。工作时间按北京时间计算，周一至周五 09:00 至 18:00，结束时刻除外 |
| human_replied、paused | 本人发言立即结束。到期须明确为 false 才可预览。缺失、暂停、非工作时段只保留待办 |
| product、version、component、description | 仅用已确认的产品字段路由，版本缺失或 all 归为 unknown，补充说明必须已脱敏 |

- 派单后 180 秒人工优先。到期必须有新快照复核，程序不会根据沉默推定无人接手。满 600 秒停止预览。每群最多预览一次，重复工单、乱序快照、身份冲突和已处理中群均有独立保护。
- 演示用内存库。自选快照复用 `.runtime/state.sqlite`，保留 HMAC 标识、模块、计数、状态和来源元数据。重复回放会去重。CLI 回放按日记录计数。不会保存原始题干、聊天内容或知识正文。保管好本地状态和校准配置。
- 本机 API 固定到 `127.0.0.1:8765`，忽略代理、拒绝重定向。健康检查不探测 Embedding，摘要轮询默认 15 分钟。工作日 17:30 后有积压时本次会话每天提醒一次。托盘仅刷新知识库状态，不监听群聊。
- 本机从问题提取引导手册中的技术词，搜索只发技术词及路由元数据，5 秒超时。AISIAM 可查运维网关及通用中间件，其余产品独立。未知产品直接追问。回放默认 BM25，避免混合检索缓存未命中产生外部调用。技术词不足时不发查询。
- 仅 high 且未降级、向量或混合检索、整体置信度与首位相似度均至少 0.75、首位状态允许且产品正确时，门控可标记 cite。观察阶段不转发知识正文。low 仅记人工参考，no_match、超时及异常走引导或追问。首响只出自本地手册和固定模板。
- 阶段二的重试表仅预留，当前无实际写入链路。真实网页版、飞书待办、个人 AI、写入令牌、只读业务库和小8均未启用。接入前需核实稳定派单 ID、脱敏卡片样例、本人发言依据、网页入口及允许的测试范围。请勿把密钥贴到聊天或配置文件。

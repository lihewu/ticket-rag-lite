# ticket-rag-lite · 飞书工单助手与 RAG 知识库

根目录为 Yaxinwork_KB，桌面工作台位于 [feishu-ticket-bot](feishu-ticket-bot/README.md)。两个工程共用本仓库及提交历史，分别使用自己的 `.venv`。在各自的工程目录执行 `.\.venv\python.exe -B -m pytest -q`，根目录的测试不会自动运行 Bot 测试。

亚信飞书工单 Bot 与人工查询共用的轻量化本地 RAG 知识库（单文件 SQLite FTS5 + 在线 Embedding + RRF 混合检索）。

## 1. 环境说明

- 本项目使用通过 `conda create -p D:\Code_Data\WorkProjects\Yaxin\Yaxinwork_KB\.venv python=3.11` 创建的**完全自包含本地环境**，不依赖全局 Python 3.9 或其他 Conda 环境（解释器位于 `.venv\python.exe`）。
- 原始存量语料目录 `D:\YaxinWork\Application\TrustWorkSpace\Knowledge_Base` 始终保持**只读**，路径配置于 `.env` 的 `CORPUS_ROOT`。

## 2. 配置与启动

在工程根目录执行以下命令。默认从 `.env.example` 读取路径配置，实际密钥只写入本地 `.env`。无密钥也可用 SQLite 全文检索。

### 双击同步和备份

在资源管理器中双击 `scripts\sync_kb.bat`，也可以为它创建桌面快捷方式。配置好本机 `.env` 后，脚本自动回到工程根目录，执行增量入库并仅对当前模型缺失的正文哈希补算向量，可能产生 API 费用。成功后创建在线备份，窗口保留新增、更新、路径变更、移除、片段及新增向量统计和快照位置。入库失败会跳过备份，修复后可以重试。

迁移存量语料时保留相对目录层级。内容哈希与 `corpus://` 路径未变的文件仅更新 `files.abs_path`，保留原有片段 ID、FTS 索引和向量。只需离线刷新路径时运行下方的 `run_ingest.bat`。

### 2.1 离线运行

```bat
.venv\python.exe -m scripts.validate_inbox
scripts\run_ingest.bat
scripts\start_api.bat
```

- 两处资料来源分别为只读的 `CORPUS_ROOT` 和工程内的 `kb_inbox`。新增 FAQ、工单先复制模板至相应目录，填写 Frontmatter 并改用业务文件名。核验规则包括 `doc_type` 与 `product` 枚举。模板本身不会入库。
- 普通入库只重建新增、变更文件，并同步移除已删除或被忽略的文件。更新解析逻辑、词典、脱敏规则或元数据映射后，使用 `scripts\run_ingest.bat --rebuild` 重新解析。仅在本机生成数据库、图片和脱敏位置记录。
- `.venv\python.exe -m scripts.verify_corpus` 会检查封版语料数量及图片路径，并提取 DOCX 图片到 `kb_assets`。增加存量手册后应复核基线数字。
- HTTP 服务只监听 `127.0.0.1:8765`。可用 `GET /v1/health` 查看本地状态、`GET /v1/sources` 获取来源和分类。`POST /v1/search` 请求示例如下。

```json
{"query":"Redis 集群建好后怎么验证？","mode":"hybrid","top_k":5,"filters":{"doc_type":["manual"]}}
```

缺少完整向量索引或向量服务超时时，混合检索会降级到 BM25。此时 `degraded=true`、`confidence=null`，最高只返回 `low`。主动指定 `bm25` 同样不给高置信度。低置信结果需人工核对，`no_match` 时不得直接引用步骤。

MCP stdio 客户端的 command 使用工程内 `.venv\python.exe` 的绝对路径，args 传 `src\mcp_server.py` 的绝对路径。可调用 `search_kb`、`get_document_section` 和 `list_sources`。更新后请重连 MCP 会话以加载新工具参数。

- `search_kb` 默认只返回命中状态、置信度、实际模式、降级标记和结果列表。结果保留正文、标题路径、出处、位置、文档及片段标识、产品、版本、文档类型、组件、评分和图片。需要适用性判断、重排依据或反馈所需的 `knowledge_key` 时，传 `verbose=true` 获取完整结果。HTTP 和 Python 检索接口保持原样。
- `list_sources` 先按 `doc_type`、`version` 和路径子串 `keyword` 筛选，再按路径排序分页。默认 `limit=20`（允许 1–100）、`offset=0`。例如 `{"keyword":"安装","limit":20,"offset":20}` 取第二页。每次将偏移量增加一页，返回条数少于 `limit` 时即已读完。

### 2.2 启用向量与评测

仅在 `.env` 不存在时从 `.env.example` 复制一次。填写 `EMBEDDING_API_KEY` 后重启已有服务。请先核对服务地址、数据授权和本地脱敏结果。

```bat
.venv\python.exe -m scripts.probe_embedding
scripts\run_ingest.bat --embed
.venv\python.exe -m eval.health_check
.venv\python.exe -m eval.run_eval
```

- 探测脚本只发送合成文本。本地脱敏覆盖数据库密码命令和中文凭据说明，向量请求另行遮盖 IPv4、网络地址、账号与疑似随机串。正则不能保证识别全部敏感数据。显式 `--embed` 发送脱敏正文，按模型和内容哈希复用向量，中断后可重跑。建好索引后，hybrid 和 vector 模式会发送未缓存的脱敏查询。`GET /v1/health?probe=true` 会发送一次合成探测请求。联网调用可能计费。
- 只跑本地基线使用 `.venv\python.exe -m eval.run_eval --offline`。评测按章节路径计算 Hit@K 和 MRR，库外误命中率统计返回 low 或 high 的占比。未实际跑通的模式标记为不可用。`accepted_hit_at_k` 同时要求前 K 命中和未被拒答，`in_scope_abstentions` 统计库内拒答。当前阈值用 20 道部署手册题和 5 道库外题初步校准，尚需用独立工单验证。
- `eval.health_check` 默认仅报告失效题。显式添加 `--archive` 才将失效题移到 `eval/archived/`。单元测试使用 `.venv\python.exe -m pytest -q`，无需真实语料或密钥。

### 2.3 独立 FAQ 评测与服务台导出

**场景 A** 用现有 9 份部署资料答真实问题。在工程根目录运行 `.venv\python.exe -m eval.calibrate_faqs`。独立题集 `eval/eval_real_faqs.jsonl` 含 16 道有章节依据的改写题和 10 道故障、新功能及跨产品拒答题。原 25 题仍由 `eval.run_eval` 单独运行。首次评测会为脱敏改写题请求查询向量，后续复用缓存。若已有 FAQ 入库，须在原库快照环境复评。

[2026-12-14 独立评测结果](eval/results/faq-20261214-170920-695672.json) 按原口径匹配相对路径和章节，多个片段可共享标题。下表衡量检索，不代表最终回答正确率。16 道正例是有意选出的可回答样本，不能用 16/26 推算业务覆盖率。

| 检索方式 | 首位命中 | 前五命中 | MRR@5 | 命中且未拒答 | 误拒 | 负例误接 |
|---|---:|---:|---:|---:|---:|---:|
| BM25 | 9/16 | 10/16 | 0.5833 | 10/16 | 0/16 | 10/10 |
| 向量 | 5/16 | 7/16 | 0.3438 | 7/16 | 3/16 | 2/10 |
| 混合 k=1 | 9/16 | 11/16 | 0.6250 | 9/16 | 3/16 | 2/10 |
| 混合 k=20 | 5/16 | 10/16 | 0.4375 | 9/16 | 3/16 | 2/10 |
| 混合 k=60 | 5/16 | 10/16 | 0.4344 | 9/16 | 3/16 | 2/10 |

保留 k=1。置信度取候选最高向量相似度，因此调整 k 只改变排序。t_low 从 0.62 降至 0.60 可把误拒降到 1/16，同时误接升至 4/10。调至 0.65 后误拒增至 5/16，误接降至 1/10。当前 t_high=0.75 没有命中，降到 0.70 后 8 道高置信题只有 5 道首位正确，含 1 道拒答题。暂保留两道阈值，补充独立工单后再评估。BM25 无向量置信度，命中仅为 low。

**场景 B** 用服务台 FAQ 扩库。原始导出只读，默认读取 `CORPUS_ROOT\_feishu_exports`，也可用 `--source` 指向本机其他目录。每个产品只放一份快照。转换不访问外部服务，忽略图片、链接目标、人员和二级分类字段，跳过无有效文本的问答。

1. 运行 `.venv\python.exe -m scripts.import_helpdesk_faqs` 查看生效量、候选文档数、净新增块数及当前模型缺失向量批次估算。估算限本轮 FAQ，未计重试。原题和已识别近义题由评测 ID 及 `eval/faq_holdout_ids.txt` 留出。可加 `--holdout-percent 10` 按稳定摘要额外抽样，留出相同答案。抽样不保证穷尽语义近似题。
2. 加 `--preview` 在 Git 忽略的 `.faq_review` 生成 `preview.jsonl` 和 `holdout.jsonl`。后者仅供本地筛选及人工口语化改写，不能直接作为评测题。复核人名、客户简称、凭据和技术内容，按需用 `--redactions .faq_review\terms.txt` 补充每行一个敏感词并重新预览。正则有漏检和误删风险。
3. 复核通过后，保持来源、抽样及补充词参数不变，将 `--preview` 换为 `--write <复核过的SHA256>`。生成 `kb_inbox/faqs/helpdesk/<产品>/*.md`，不覆盖有改动的文件。遇到过期文件须先人工核对。用 `.venv\python.exe -m scripts.validate_inbox` 验证。检索时显式传 `filters.product` 限定 AISIAM、老版本4A 或 AISCSA6.0，未传过滤条件时会跨产品搜索。
4. 确认出网范围与批次数后再执行带 `--embed` 的入库或双击同步。不要提交导出、复核文件、业务 Markdown 或识别词表。

### 2.4 扩库后的评测口径

[2026-12-14 扩库前后对照](eval/results/faq-expansion-20261214.json) 沿用原有 26 题和 25 题标签。正式库已加入 1,112 份脱敏 FAQ。下表给出 26 题集混合检索 k=1 的结果。

| 检索范围 | 原章节 Hit@5 | 命中且未拒答 | 库内误拒 | 原拒答题返回 low 或 high |
|---|---:|---:|---:|---:|
| 扩库前 | 11/16 | 9/16 | 3/16 | 2/10 |
| 扩库后全库 | 9/16 | 9/16 | 1/16 | 8/10 |
| 扩库后限定部署资料 | 12/16 | 10/16 | 3/16 | 2/10 |

三组均无 high。新增 FAQ 可能提供原标签未收录的答案，8 道 low 仍需逐题复核。部署问题可传 `filters={"doc_type":["manual","script","config"]}`，FAQ 问题按已知产品过滤。过滤候选后 BM25 仍使用全表词频。扩库后复核使用下节标签，原题集保留用于回归。

### 2.5 扩库标签与 Bot 引用限制（2026-12-15）

从工程根目录运行 `.venv\python.exe -m eval.evaluate_expanded`。程序在本地按稳定题号合并 [复核标签](eval/expanded_labels.json) 与原 26 题，按 FAQ 文件摘要和当前章节验证来源，检查留出题是否误入库。原始评测题不修改。含 FAQ 标题的完整题集仅写入 Git 忽略的 `.faq_review/eval_expanded.jsonl`。缺失查询向量或来源失效时直接报错，不请求外部服务。复用旧标签评估新快照前应再次核查拒答题。

本次逐题复核原 10 道负例，老版本 4A 票据转发有独立 FAQ 依据，改为可回答。MinIO API 端口题补充 FAQ 来源。[三路复评报告](eval/results/expanded-20261215-103412-554818.json) 使用相同的 17 道可回答题和 9 道拒答题比较全库与按工单产品过滤的结果。两组混合检索 Hit@5 均为 10/17，误拒 1/17，负例中 7/9 返回 low，均无 high。MRR@5 从 0.4284 变为 0.4314。未更改 RRF 和阈值。

Bot 调用侧可按下例使用现有接口。产品来自工单字段，不需要从问题推断。AISIAM 同时包含运维网关与通用中间件资料。未知产品先追问，明确为部署问题时可传 `deployment=True`。不传 filters 的 HTTP / MCP 旧客户端继续查全库。

```python
from src.bot_policy import reply_context, ticket_filters
from src.retriever import search_kb

filters = ticket_filters("老版本4A")
response = search_kb(question, filters=filters)
context = reply_context(response)
```

HTTP 客户端可将同一 filters 传给 `POST /v1/search`，返回的 JSON 交给 `reply_context`。只将 context 交给生成端，勿透传原响应。no_match 要求追问，low 或降级要求复核，两者都不附带正文。仅 high 且首位自身相似度达到高阈值时允许引用首位。

通过本机 ASGI 接口对 26 题分别测试全库和指定产品。全库有 7 道题的前五候选含其他产品，共 16 条，指定产品后为 0。两组均为 23 次复核、3 次追问。产品过滤能隔离来源，仍需识别同产品的相似故障。真实飞书工单联调待完成。

### 2.6 飞书工单助手

双击 [启动桌面工作台](feishu-ticket-bot/start_tray.bat) 可回放本地合成工单。当前为 Dry-Run，不登录飞书、不发送消息。工作台通过 `127.0.0.1:8765` 访问本机知识库。环境准备、脱敏快照和窗口唤醒见 [Bot 使用说明](feishu-ticket-bot/README.md)。

#### 早期离线示例

双击 `scripts\demo_ticket_bot.bat` 可模拟待响应工单的 3 分钟人工优先窗口。Bot 在 [ticket_bot](ticket_bot/README.md) 中独立运行，只生成本地待办及首响预览。演示使用合成快照，不读写真实工单群。运行状态、本地规则和脱敏样本保存在 Git 忽略的 `.ticket_bot/` 目录。

### 2.7 v2.2 反馈与审核

首次升级前运行 `.venv\python.exe -m scripts.backup_kb` 创建快照，再运行 `.venv\python.exe -m src.feedback_cli summary`。初始化会原地迁移 2.1，回填 `knowledge_key` 与 `content_revision`，保留 FTS 行号及向量。重启已有 API 和 MCP 进程。双击 `scripts\start_api.bat` 后从本机打开 [工单知识台](http://127.0.0.1:8765/ui)。只允许本机访问，请勿反向代理、转发端口或在不受信任的多人环境共享此服务。本机进程属于信任边界，CSRF 与会话 Cookie 用于拦截跨站写入，不能隔离同一系统账户下的恶意进程。

1. 在「工单打标」选择实际采用的来源。标记执行无效前需确认场景可比且已按原方案执行。部分有效会生成补充草稿，错误或过期立即暂停对应修订和场景的自动引用。略过不计分，无来源时可记录知识缺失。最近反馈可以修正或撤销。
2. 在「录入知识」填写已核实的通用经验。系统先脱敏，再用本地 BM25 查重，只写待审草稿。审核时逐份核对客户、人名、账号、凭据、适用条件及解决步骤。在「待审草稿箱」逐条勾选或使用「全选 / 取消全选」，部分选中时显示半选。操作栏实时显示「已选择 X 条，共 Y 条」，未选时禁用两个批量按钮。放行或丢弃前请在弹窗核对动作及数量，取消会保留选择。确认放行后移入 `kb_inbox/tickets/` 或 `kb_inbox/faqs/`，仅更新所选文档及 FTS。丢弃会移除所选草稿。
3. 「草稿箱」展示当前模型在全库缺失的去重片段数和预计批次。只有看到预估后明确点击「确认联网补算」才调用与 `--embed` 相同的增量补算逻辑。计划变化需重新确认。新片段未补齐向量期间，既有检索策略会降级至 BM25。
4. 在「知识复核」查看提案和待复核项。可以停用当前场景，或为该修订与组件设置允许引用的明确版本列表。未知场景不获得权重，无法排除已阻断范围时转人工。检索结果中的 `base_rrf_score`、`feedback_factor` 和 `override_status` 用于核查，客户回复必须继续调用 `reply_context`。
5. 命令行也可操作。运行 `.venv\python.exe -m src.feedback_cli` 加下列子命令。CLI 先展示预览，由管理员输入 `YES` 确认。请勿将此命令授权给模型或 Bot。

```text
summary
list
approve <proposal_id>
publish-draft <draft_id> [<draft_id> ...]
discard-draft <draft_id> [<draft_id> ...]
override <override_id> disabled
override <override_id> version_scoped --version V6.0.11
```

#### Bot 与 MCP 对接

- 默认关闭 `KB_HTTP_WRITE_ENABLED` 与 `KB_MCP_WRITE_ENABLED`。本机 UI 独立使用管理员会话。MCP 始终可读 `get_feedback_stats`，写开关仅增加 `feedback_kb(payload)` 和 `save_ticket_qa(payload)` 两个待审工具。
- 需要上报时在本机 `.env` 配置随机且长期稳定的 `TICKET_HASH_SALT`，与随机的 `KB_FEEDBACK_TOKEN` 分开保管。开启 `KB_HTTP_WRITE_ENABLED=true` 后重启服务。不要更换已有盐值，换盐会使历史工单无法去重。工单标识用 `ticket_id_hash`（同盐 HMAC-SHA256 小写十六进制）或由本地服务转换的 `ticket_id`，两者只传一个。
- 写入客户端先携带 `X-KB-Token` 调用 `GET /v1/feedback/csrf`。所有外部 POST 使用 `Host: 127.0.0.1:8765`、`Origin: http://127.0.0.1:8765`、`X-KB-Token`、返回的 `X-KB-CSRF` 和 JSON 请求体。每个操作生成唯一 `idempotency_key`，重试保持不变。Token 不具备复核、发布或开启重排权限。
- `POST /v1/tickets/ref` 上报脱敏标签与来源，`GET /v1/ui/summary` 查询待办数量和 `calibration_ready`。下例中来源键与修订必须来自当前检索结果。用 `filters` 限制产品及文档范围，另传 `scenario={"version":"V6.0.11","component":"redis"}` 告知实际工单场景，避免误把通用文档的 `all` 当成工单版本。

```json
{"idempotency_key":"demo-ref-01","ticket_id":"synthetic-01","product":"AISIAM",
 "version":"unknown","component":"","display_label":"合成测试",
 "cited_sources":[{"knowledge_key":"<来源标识>","content_revision":"<修订指纹>",
 "title_path":"<章节>","hit_status":"high","action_taken":"cite"}]}
```

- `GET /v1/feedback/stats` 接收 `knowledge_key` 和场景参数。`POST /v1/feedback/propose` 提交工单标识、场景、单条来源标识与修订、`outcome`、可选 `reason` 和幂等键。修正或撤销使用 `action=amend/revoke` 与 `feedback_id`。`ineffective` 要求 `executed=true` 和 `comparable=true`。`not_applicable` 要求 `sub_reason` 为 `not_executed`、`irrelevant_retrieval` 或 `kb_missing`。提案 24 小时有效，必须先在 UI 或 CLI 确认。随后 `POST /v1/feedback/commit` 持原幂等键、`proposal_id` 和 `payload_sha256` 获取幂等回执。提交 `confirmed=true` 无效。
- `POST /v1/drafts/ticket-qa` 接收幂等键、场景、`problem`、`steps` 和可选的 `cause`、`verification`、`doc_type`、关联工单或来源。仅支持生成待审草稿。HTTP 失败返回 `detail` 错误码，不回显原始文本。

#### 独立离线校准

`retrieval_config.yaml` 中初始 `feedback_rerank.enabled=false`，参数保留 `TBD`。30 个去重有效工单仅触发提醒，略过、未采用和已撤销项不计入。只在完整、相同场景内按半衰期衰减已解决与确认无效的样本。候选因子为 `clamp(1 + alpha * (正样本权重 - neg_weight * 负样本权重) / (1 + 正样本权重 + 负样本权重))`，样本不足保持 1。此公式和实验网格仅用于离线标定，不能改变置信度或拒答判断。

在本地准备 Git 忽略的 `eval/feedback_holdout.jsonl`，沿用原评测题字段，每行另带唯一的 `ticket_id_hash` 和实际 `scenario`。只使用独立脱敏工单，保留可回答和应拒答两类。必须预先具有同模型的本地查询向量缓存。运行 `.venv\python.exe -m eval.evaluate_feedback` 或在管理台达标后运行离线评测。重复、与历史反馈重叠、来源失效或缺少缓存会停止评测，不自动联网。聚合报告写入 `eval/results/feedback-*.json`，包含配置指纹和各组指标。仅在负例误接不升、实际高置信引用准确率不降且 Top-1 和 MRR@5 均提升时推荐，有一组无高置信引用时暂缓。页面只接受本进程生成且仍匹配当前数据的达标报告。批准或关闭会更新本机 `retrieval_config.yaml`，其他常驻进程需重启。

## 3. Git 与数据安全规范

- **双远程仓库同步推送**：`origin` 已配置为同时推送 **GitHub**（`git@github.com:lihewu/ticket-rag-lite.git`）与 **Gitee**（`git@gitee.com:lihang828/ticket-rag-lite.git`），执行 `git push origin main` 即可一并更新两个远端；另设有独立别名 `github` / `gitee` 供单独排查使用。
- `.gitignore` 已默认屏蔽 `.env`、`.venv/`、`kb.sqlite*`、`kb_assets/`、`backups/`、`logs/` 以及 `kb_inbox/` 下的真实业务文档（仅保留 `kb_inbox/TEMPLATE.md`），防止未脱敏内部资料随代码推送到 `remote`。
- 严禁将真实业务文档或 `.env` 强制提交到远端仓库。

## 4. `kb.sqlite` 备份与恢复规范

- `backups\` 快照用于**节省全量解析与向量重建时间**，必须通过 `scripts\backup_kb.py`（调用 `sqlite3.Connection.backup()`）生成，严禁直接文件拷贝。
- **恢复 5 步硬流程**（不可跳过，否则 `-wal`/`-shm` 会抵消恢复或报 `WinError 32`）：
  1. 停止 `rag_api` 与 `mcp_server` 服务；
  2. 确认关闭全部 `kb.sqlite` 连接；
  3. 删除 `kb.sqlite-wal` 与 `kb.sqlite-shm`；
  4. 用备份文件替换 `kb.sqlite`；
  5. 重新启动服务。

## 5. 更换 Embedding 模型

`meta` 表记录了当前索引使用的 `embedding_model` 与 `embedding_dim`。若在 `.env` 中更换模型，须重新运行 `scripts\run_ingest.bat --embed`，等待新模型向量全部写入并重启服务，严禁不同模型向量混库计算。

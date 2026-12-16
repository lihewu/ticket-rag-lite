# Yaxinwork_KB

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

MCP stdio 客户端的 command 使用工程内 `.venv\python.exe` 的绝对路径，args 传 `src\mcp_server.py` 的绝对路径。可调用 `search_kb`、`get_document_section` 和 `list_sources`。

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

### 2.6 飞书工单 Bot 基础工程

双击 `scripts\demo_ticket_bot.bat` 可模拟待响应工单的 3 分钟人工优先窗口。Bot 在 [ticket_bot](ticket_bot/README.md) 中独立运行，只生成本地待办及首响预览。演示使用合成快照，不读写真实工单群。运行状态、本地规则和脱敏样本保存在 Git 忽略的 `.ticket_bot/` 目录。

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

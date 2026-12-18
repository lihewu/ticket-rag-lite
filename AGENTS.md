# AGENTS.md — Yaxinwork_KB 项目级交接与开发规范

> **作用范围**：本文件为项目级指令，**仅作用于当前项目目录 `D:\Code_Data\WorkProjects\Yaxin\Yaxinwork_KB\`**，不会影响电脑上的其他项目或全局配置。

---

## 项目范围与版本管理

- 飞书工单 Bot 与 RAG 知识库同属 `ticket-rag-lite`。本地仓库根目录为 `Yaxinwork_KB\`，正式 Bot 源码位于 `feishu-ticket-bot\`，保留 `ticket_bot\` 作为早期离线示例。
- 所有源码由根仓库 `main` 管理，使用同一 `origin` 双推 GitHub 和 Gitee。禁止在子目录中另行初始化 Git、创建子模块或单独推送。后续开发、启动和维护均使用根仓库内的 Bot 子目录。
- 两个工程分别使用自己的 Python 环境和测试目录，经本机 HTTP 联动。Bot 继续强制 `dry_run: true`，不接入真实工单群。改动 Bot 前阅读 `feishu_ticket_bot_spec.md` 和 `feishu-ticket-bot/README.md`。
- 在根目录运行 `.\.venv\python.exe -B -m pytest -q` 测试知识库。在 `feishu-ticket-bot\` 内用同样的相对命令单独测试 Bot。根目录 pytest 只收集知识库测试，跨工程改动需两套都验证。

## 一、开工前必读文件顺序（写任何代码前必须先读）

> **文档目录导览**：`D:\文档\Markdown\ProjectText\亚信_飞书工单Bot\README.md`（2026-12-17 已整理为 `01_需求与技术规格\`、`02_开发日志\`、`03_使用手册\` 三个子目录，严禁再把文档散放于根目录）。

1. **最新工作日志（最先读）**
   - 目录：`D:\文档\Markdown\ProjectText\亚信_飞书工单Bot\02_开发日志\`
   - 读取文件名最新的 `工作日志_YYYY-MM-DD.md`（例如 `工作日志_2026-12-16.md` / `工作日志_2026-12-17.md`），了解当前阶段、已完成项与待办 TODO。
2. **目录结构与实测封版规格（开发主基准）**
   - `D:\文档\Markdown\ProjectText\亚信_飞书工单Bot\01_需求与技术规格\Yaxinwork_KB_目录结构修订.md`（v2.2 封版）
   - 重点遵守**第六节 B1–B6、D1–D12** 实测定稿铁律及**第七节 D13–D18** 工程规格。
3. **需求分析、反馈增补与对外接口契约**
   - `D:\文档\Markdown\ProjectText\亚信_飞书工单Bot\01_需求与技术规格\亚信_工单Bot+Rag.md`（v2.2 封版）
   - `D:\文档\Markdown\ProjectText\亚信_飞书工单Bot\01_需求与技术规格\Yaxinwork_KB_工单知识反馈需求增补.md`（v2.2 需求封版定稿）
   - 进入阶段 2 与飞书工单 Bot 联调时，同步阅读：`D:\文档\Markdown\ProjectText\亚信_飞书工单Bot\01_需求与技术规格\feishu_ticket_bot_spec.md`（v2.2 封版）。
4. **使用手册与仓库内已落盘基础文件**
   - 使用手册：`D:\文档\Markdown\ProjectText\亚信_飞书工单Bot\03_使用手册\工单知识管理台使用手册.md`
   - 仓库文件：`README.md`、`src/schema.sql`、`pyproject.toml`、`metadata_rules.yaml`、`retrieval_config.yaml`、`custom_dict.txt`、`.kbignore`、`.gitignore`、`.env.example`。

---

## 二、开发硬约束（必须严格遵守）

### 1. 架构已封版，严禁擅自推翻或返工
直接按规格文档落地，B1–B6 / D1–D11 核心红线速查：
- **导入约定（B1）**：统一包风格（`from src.xxx import ...`、`python -m src.xxx`），`pyproject.toml` 使用 `pythonpath = ["."]`；`mcp_server.py` 与 `rag_api.py` 顶部加 3 行 `PROJECT_ROOT` 入口自举（不依赖 `cwd`）。
- **SQLite 连接与外键（B4）**：`src/db.py` 必须使用 `sqlite3.connect(db_path, isolation_level=None)`，连接后**第一条语句**强制 `PRAGMA foreign_keys=ON`，随后设置 `PRAGMA journal_mode=WAL` 与 `PRAGMA busy_timeout=5000`；写操作使用显式 `BEGIN IMMEDIATE` / `COMMIT`。
- **FTS5 与查询构造（B2/B3/B5）**：普通 FTS5 表（`rowid = chunks.id`），在显式事务中与 `chunks` 同步增删；tokenizer 固定 `unicode61 tokenchars '_-'`（不加 `.`）；查询侧过滤纯标点与高频停用词后，每个 token 双引号转义并用显式 **`OR`** 拼接（`safe_match_expr`）。
- **检索评分与降级（B6/D9）**：参数外置 `retrieval_config.yaml`（`top_n = max(20, 3 * top_k)`）；`confidence` 固定取全部结果最高 `vector_sim`；Embedding API 异常降级（`degraded=true`）或主动 `mode="bm25"` 时，`confidence` 为 `null` 且 `hit_status` 上限锁定为 `low`。
- **清洗、切分与图片（D1–D5）**：
  - `cleaner.py` 同时跳过围栏代码块与行内代码；文件读取统一 `utf-8-sig` + `GB18030` 兜底；
  - 代码块硬上限 **1200 字符/chunk**（超长按行切 + 保留首行上下文头 + 约 80 字符重叠）；短章节合并到 `400~800`；面包屑只存 `title_path`，`content` 头部最多拼一次；
  - `.docx` 跳过 TOC 目录段落，179 张内嵌图片解压至 `kb_assets\<docx名>\`（`kb_assets://`）；`.md` 图片经 `urllib.parse.unquote` 后存 `corpus://`。
- **入库/查询双向脱敏与测试夹具（D6/D11）**：`sanitizer.py` 同时作用于入库与查询侧（包含按命令上下文识别 `-p`/`-u` 规则）；单元测试夹具放 `tests/fixtures/`，严禁依赖外部只读语料。

### 2. 原始语料目录严格只读
- 存量原始文档目录 `D:\YaxinWork\Application\TrustWorkSpace\Knowledge_Base\` **严格只读，绝不创建、修改或删除其中任何文件**。
- 迁移前的原目录同样只读并保留，由用户自行决定是否清理。保持 `corpus://` 相对路径不变。

### 3. 运行时与依赖安装限制
- 知识库固定使用项目本地独立 Python 环境：`D:\Code_Data\WorkProjects\Yaxin\Yaxinwork_KB\.venv\python.exe`（Python 3.11.18 / SQLite 3.54.1，11 个核心与测试包已安装并锁版于 `requirements.txt` / `requirements-dev.txt`）。
- Bot 固定使用 `D:\Code_Data\WorkProjects\Yaxin\Yaxinwork_KB\feishu-ticket-bot\.venv\python.exe`。Bot 的 `.venv` 和 `.runtime` 均为子目录内的本机实体目录，前者存放独立依赖，后者保存状态和单实例锁。不要改回目录联接或使用知识库解释器运行 Bot。严禁提交虚拟环境、运行数据、凭据、私有配置和快照。
- 严禁重建 `.venv`、严禁向全局 Python 安装包。
- 若后续确需新增任何软件或 Python 依赖包，**必须先向用户说明拟安装的包名、安装方式（项目本地/用户级/系统级）和完整目标安装路径，等待用户手动明确确认后方可执行**。

### 4. 数据防泄密规范
- 严禁将 `.env`、`.venv/`、`kb.sqlite*`、`kb_assets/`、`backups/`、`logs/` 以及 `kb_inbox/` 下除 `TEMPLATE.md` 外的任何真实业务文档提交至 Git。
- 严禁在控制台或 `logs/` 中打印明文密码、API Key 或未脱敏的原始用户 `query`。

---

## 三、双仓同步推送铁律（每次更新代码必须执行）

- 本仓库 `origin` 已配置为 SSH 双推：
  - **GitHub**：`git@github.com:lihewu/ticket-rag-lite.git`
  - **Gitee**：`git@gitee.com:lihang828/ticket-rag-lite.git`
- **每次更新代码并完成相关测试/验证后，必须执行**：
  1. 核对 `git status --short` 确保未包含敏感文件或真实数据文档；
  2. 提交并执行 `git push origin main`，**一并推送到 GitHub 与 Gitee 两个远程仓库**；
  3. 核验两端 `ls-remote` 或推送输出均成功；若任一端推送失败，必须立即明确告知用户报错详情，不可静默忽略。

---

## 四、工作日志留档铁律（每次执行完一个 task 必须执行）

- **每完成一个 task，必须更新工作日志进行留档记录**：
  - 目录：`D:\文档\Markdown\ProjectText\亚信_飞书工单Bot\02_开发日志\`（**禁止直接写在 `亚信_飞书工单Bot\` 根目录**）
  - 文件名：`工作日志_YYYY-MM-DD.md`（若当天文件已存在，则在其末尾追加本次 task 记录并更新 TODO 勾选状态；若跨天则新建当日文件并承接最新状态与未完成 TODO）。
  - 每次日志记录须包含：**完成事项、核心验证/测试结果、对应 Git commit hash（如有提交）、以及最新剩余 TODO**，保证下一位接手的 Agent 可以无缝延续。

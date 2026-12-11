# Yaxinwork_KB

亚信飞书工单 Bot 与人工查询共用的轻量化本地 RAG 知识库（单文件 SQLite FTS5 + 在线 Embedding + RRF 混合检索）。

## 1. 环境说明

- 本项目使用通过 `conda create -p D:\Code_Data\WorkProjects\Yaxin\Yaxinwork_KB\.venv python=3.11` 创建的**完全自包含本地环境**，不依赖全局 Python 3.9 或其他 Conda 环境（解释器位于 `.venv\python.exe`）。
- 原始存量语料目录 `D:\Code_Data\agy_projects\亚信Work` 始终保持**只读**，路径配置于 `.env` 的 `CORPUS_ROOT`。

## 2. 配置与启动

1. 复制 `.env.example` 为 `.env`，填入 `EMBEDDING_API_KEY`（默认使用硅基流动 SiliconFlow `BAAI/bge-m3`）。
2. 增量入库（阶段 1 完成后可用）：
   ```bat
   scripts\run_ingest.bat
   ```
3. 启动工单 Bot HTTP 接口（`127.0.0.1:8765`，阶段 2 完成后可用）：
   ```bat
   scripts\start_api.bat
   ```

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

`meta` 表记录了当前索引使用的 `embedding_model` 与 `embedding_dim`。若在 `.env` 中更换模型，须重新运行全量向量重算，严禁不同模型向量混库计算。

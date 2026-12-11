-- Yaxinwork_KB SQLite Schema (v2.1 sealed)
-- Connection requirements enforced by src/db.py:
--   sqlite3.connect(db_path, isolation_level=None)
--   PRAGMA foreign_keys=ON;   (MUST be first statement outside transaction)
--   PRAGMA journal_mode=WAL;
--   PRAGMA busy_timeout=5000;

-- 1. 库级元信息（防止切换 Embedding 模型后混库）
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- 2. 文件清单与增量状态
CREATE TABLE IF NOT EXISTS files (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    rel_path    TEXT NOT NULL UNIQUE,   -- 如 corpus://... 或 inbox://...
    abs_path    TEXT NOT NULL,
    file_type   TEXT NOT NULL,          -- md / docx / sh / xlsx / sql / yml
    doc_type    TEXT NOT NULL,          -- manual / faq / ticket / script / config
    product     TEXT NOT NULL DEFAULT 'AISIAM',
    version     TEXT NOT NULL DEFAULT 'all',
    component   TEXT NOT NULL DEFAULT '',
    sha256      TEXT NOT NULL,
    mtime       REAL NOT NULL,
    status      TEXT NOT NULL DEFAULT 'active',  -- active / superseded
    updated_at  TEXT NOT NULL
);

-- 3. 切分后的知识片段（脱敏后原文）
CREATE TABLE IF NOT EXISTS chunks (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    file_id       INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    chunk_index   INTEGER NOT NULL,
    title_path    TEXT NOT NULL DEFAULT '',  -- 如 "二、软件安装 > 2.1 中间件安装"
    location      TEXT NOT NULL DEFAULT '',  -- 如 "L120-L165" / "Sheet:menu Row 1-40"
    content       TEXT NOT NULL,             -- 脱敏后的完整可读片段（标题前缀最多拼一次）
    content_hash  TEXT NOT NULL,             -- content 的 sha256，用于复用向量缓存
    images_json   TEXT NOT NULL DEFAULT '[]',-- 带 scheme 图片引用（corpus://... / kb_assets://...）
    doc_type      TEXT NOT NULL,
    product       TEXT NOT NULL,
    version       TEXT NOT NULL,
    component     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chunks_file_id ON chunks(file_id);
CREATE INDEX IF NOT EXISTS idx_chunks_filter ON chunks(doc_type, product, version, component);
CREATE INDEX IF NOT EXISTS idx_chunks_hash ON chunks(content_hash);

-- 4. FTS5 全文索引（普通 FTS5 表，rowid = chunks.id；必须与 chunks 在显式事务内同步增删）
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    segmented_title,
    segmented_content,
    tokenize = "unicode61 tokenchars '_-'"
);

-- 5. 向量缓存表（float32 BLOB，L2 归一化）
CREATE TABLE IF NOT EXISTS chunk_embeddings (
    content_hash     TEXT NOT NULL,
    embedding_model  TEXT NOT NULL,
    dim              INTEGER NOT NULL,
    vector_blob      BLOB NOT NULL,          -- numpy.float32.tobytes()
    created_at       TEXT NOT NULL,
    PRIMARY KEY (content_hash, embedding_model)
);

-- 6. 查询向量本地缓存（避免评测集/高频重复查询重复计费）
CREATE TABLE IF NOT EXISTS query_embeddings (
    query_hash       TEXT NOT NULL,          -- 脱敏后 query 的 sha256
    embedding_model  TEXT NOT NULL,
    dim              INTEGER NOT NULL,
    vector_blob      BLOB NOT NULL,
    created_at       TEXT NOT NULL,
    PRIMARY KEY (query_hash, embedding_model)
);

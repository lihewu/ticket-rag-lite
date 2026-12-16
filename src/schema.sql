-- Yaxinwork_KB SQLite Schema (v2.2)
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
    knowledge_key TEXT NOT NULL DEFAULT '',
    content_revision TEXT NOT NULL DEFAULT '',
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
CREATE INDEX IF NOT EXISTS idx_chunks_knowledge_key ON chunks(knowledge_key);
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

-- 7. 工单反馈当前有效态（按工单摘要+修订+场景幂等去重，D13/D15）
CREATE TABLE IF NOT EXISTS knowledge_feedback (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id_hash    TEXT NOT NULL,          -- HMAC-SHA256(TICKET_HASH_SALT, raw_ticket_id)
    knowledge_key     TEXT NOT NULL,
    content_revision  TEXT NOT NULL,
    product           TEXT NOT NULL,
    version           TEXT NOT NULL,          -- 未知填 "unknown"，禁止冒充 "all"
    component         TEXT NOT NULL DEFAULT '',
    outcome           TEXT NOT NULL,          -- resolved | partial | ineffective | wrong_or_outdated | not_applicable
    sub_reason        TEXT NOT NULL DEFAULT '', -- not_executed | irrelevant_retrieval | kb_missing
    reason_redacted   TEXT NOT NULL DEFAULT '', -- 经 sanitizer + business_sanitizer 脱敏
    actor_id          TEXT NOT NULL,
    idempotency_key   TEXT NOT NULL UNIQUE,
    is_revoked        INTEGER NOT NULL DEFAULT 0,
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL,
    UNIQUE(ticket_id_hash, knowledge_key, content_revision, product, version, component)
);
CREATE INDEX IF NOT EXISTS idx_kf_lookup ON knowledge_feedback(knowledge_key, product, version, component, is_revoked);

-- 8. 反馈变更不可变流水（create / amend / revoke 全量可追溯，D15）
CREATE TABLE IF NOT EXISTS knowledge_feedback_events (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    feedback_id       INTEGER NOT NULL REFERENCES knowledge_feedback(id),
    action            TEXT NOT NULL,          -- create | amend | revoke
    outcome           TEXT NOT NULL,
    sub_reason        TEXT NOT NULL DEFAULT '',
    reason_redacted   TEXT NOT NULL DEFAULT '',
    actor_id          TEXT NOT NULL,
    idempotency_key   TEXT NOT NULL,
    created_at        TEXT NOT NULL
);

-- 9. 场景/章节级知识治理覆写表（严禁直接改动只读原始语料，D13/D15）
CREATE TABLE IF NOT EXISTS knowledge_overrides (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    knowledge_key         TEXT NOT NULL,
    content_revision      TEXT NOT NULL DEFAULT '', -- 空表示覆盖该 key 全修订
    product               TEXT NOT NULL,
    version               TEXT NOT NULL DEFAULT '', -- 空表示该产品全版本；version_scoped 时填生效白名单
    component             TEXT NOT NULL DEFAULT '',
    override_state        TEXT NOT NULL,          -- pending_review | version_scoped | disabled
    allowed_versions_json TEXT NOT NULL DEFAULT '[]',
    replacement_key       TEXT NOT NULL DEFAULT '',
    approved_by           TEXT NOT NULL DEFAULT '',
    note_redacted         TEXT NOT NULL DEFAULT '',
    updated_at            TEXT NOT NULL,
    UNIQUE(knowledge_key, content_revision, product, version, component)
);

-- 10. 两阶段确认提案表（防 Prompt Injection，D17）
CREATE TABLE IF NOT EXISTS pending_actions (
    proposal_id       TEXT PRIMARY KEY,
    action_type       TEXT NOT NULL,          -- feedback_kb | override_kb
    payload_json      TEXT NOT NULL,          -- 仅存脱敏后摘要与结构化键，严禁存明文凭据
    payload_sha256    TEXT NOT NULL,
    actor_id          TEXT NOT NULL,
    idempotency_key   TEXT NOT NULL UNIQUE,
    status            TEXT NOT NULL DEFAULT 'pending', -- pending | committed | expired | cancelled
    expires_at        TEXT NOT NULL,
    created_at        TEXT NOT NULL,
    committed_at      TEXT NOT NULL DEFAULT ''
);

-- 11. 近期工单与引用关联队列表（支撑 /ui 空闲集中打标与 Bot 托盘角标，v2.2）
CREATE TABLE IF NOT EXISTS recent_ticket_refs (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id_hash     TEXT NOT NULL UNIQUE,
    display_label      TEXT NOT NULL DEFAULT '', -- 脱敏工单标题/简短时间摘要，严禁存敏感账号客户名
    product            TEXT NOT NULL,
    version            TEXT NOT NULL DEFAULT 'unknown',
    component          TEXT NOT NULL DEFAULT '',
    cited_sources_json TEXT NOT NULL DEFAULT '[]',-- 含 knowledge_key / content_revision / title_path / hit_status / action_taken
    review_status      TEXT NOT NULL DEFAULT 'pending', -- pending | marked | ignored
    created_at         TEXT NOT NULL,
    updated_at         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_rtr_status ON recent_ticket_refs(review_status, updated_at);

-- 审计流水仅能追加，修正和撤销另写事件。
CREATE TRIGGER IF NOT EXISTS feedback_event_no_update
BEFORE UPDATE ON knowledge_feedback_events BEGIN
    SELECT RAISE(ABORT, 'feedback events are immutable');
END;
CREATE TRIGGER IF NOT EXISTS feedback_event_no_delete
BEFORE DELETE ON knowledge_feedback_events BEGIN
    SELECT RAISE(ABORT, 'feedback events are immutable');
END;
CREATE UNIQUE INDEX IF NOT EXISTS idx_feedback_event_request ON knowledge_feedback_events(idempotency_key);
CREATE INDEX IF NOT EXISTS idx_feedback_ticket ON knowledge_feedback(ticket_id_hash, is_revoked);
INSERT OR IGNORE INTO meta(key,value) VALUES ('index_version','0'),('feedback_version','0');
INSERT INTO meta(key,value) VALUES ('schema_version','2.2')
ON CONFLICT(key) DO UPDATE SET value='2.2' WHERE value='2.1';

"""跨文档高风险重复内容防护。

三层分离管理：
1. risk_fingerprints       经审批禁止跨文档复入的完整高风险正文指纹（精确哈希 + 归一化哈希）
2. chunk_exclusions        既有来源排除规则（按 rel_path + content_hash，仍独立生效）
3. duplicate_review_candidates  待审/已报告候选（精确命中新副本暂存待审；近似/空白/同标题仅报告）

约束：
- 只有完整正文精确命中 active 风险指纹的新增/变更片段才会暂存待审，不写入 chunks/FTS。
- 同一来源文件已有排除规则时沿用原来源规则与重切片校验，不将正常邻居片段误隔离。
- 近似、部分重合、仅空白相同、同标题、跨版本等只记录复核候选，不自动改动。
- 不删除、不改写源文件或既有 chunks/FTS/向量；解除单条规则后重新同步即可恢复发布。
"""
import argparse
from contextlib import nullcontext
import hashlib
import json
from pathlib import Path

from src import db
from src.config import DB_PATH
from src.sanitizer import sanitize


def sha256_text(text):
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def sanitized_content(content):
    return sanitize(content or "")


def normalized_hash_of(content):
    return sha256_text(db.normalize_for_exclusion(content or ""))


def _bigrams(text):
    return {text[i:i + 2] for i in range(max(0, len(text) - 1))}


def _tx(conn):
    return nullcontext() if conn.in_transaction else db.transaction(conn)


def seed_fingerprints(conn):
    """从已审批的来源排除规则登记完整风险正文指纹，并建立审计关联。幂等。"""
    created = 0
    linked = 0
    with _tx(conn):
        rules = [dict(r) for r in conn.execute(
            "SELECT * FROM chunk_exclusions WHERE active=1 ORDER BY id")]
        grouped = {}
        for rule in rules:
            grouped.setdefault(rule["content_hash"], []).append(rule)
        for content_hash, rows in grouped.items():
            texts = [r["normalized_content"] for r in rows if r["normalized_content"]]
            if not texts:
                raise ValueError(f"排除规则缺少归一化正文，无法登记风险指纹: {[r['id'] for r in rows]}")
            normalized = texts[0]
            normalized_hash = sha256_text(normalized)
            existing = conn.execute("SELECT * FROM risk_fingerprints WHERE content_hash=?",
                                    (content_hash,)).fetchone()
            if existing is None:
                reason = (f"来源排除规则#{','.join(str(r['id']) for r in rows)}："
                          f"{rows[0]['reason'] or '经审批高风险知识'}")
                approved_by = ",".join(sorted({r["approved_by"] for r in rows if r["approved_by"]})) \
                    or "local-maintainer"
                cur = conn.execute(
                    """INSERT INTO risk_fingerprints
                       (content_hash, normalized_hash, content_length, risk_scope, reason, approved_by, active)
                       VALUES (?,?,?,?,?,?,1)""",
                    (content_hash, normalized_hash, len(normalized), "manual_chunk_high_risk",
                     reason, approved_by))
                fingerprint_id = cur.lastrowid
                created += 1
            else:
                fingerprint_id = existing["id"]
            for rule in rows:
                cur = conn.execute(
                    """INSERT OR IGNORE INTO risk_fingerprint_rules(fingerprint_id, exclusion_id)
                       VALUES (?,?)""", (fingerprint_id, rule["id"]))
                linked += cur.rowcount
    return {"fingerprints_total": conn.execute("SELECT count(*) FROM risk_fingerprints").fetchone()[0],
            "fingerprints_created": created, "links_created": linked,
            "active_fingerprints": conn.execute(
                "SELECT count(*) FROM risk_fingerprints WHERE active=1").fetchone()[0]}


def _active_fingerprints(conn):
    rows = conn.execute(
        """SELECT rf.id, rf.content_hash, rf.normalized_hash, rf.content_length,
                  ce.normalized_content AS normalized_content, ce.title_path AS title_path
           FROM risk_fingerprints rf
           JOIN risk_fingerprint_rules l ON l.fingerprint_id=rf.id
           JOIN chunk_exclusions ce ON ce.id=l.exclusion_id
           WHERE rf.active=1
             AND ce.id=(SELECT MIN(l2.exclusion_id) FROM risk_fingerprint_rules l2
                        WHERE l2.fingerprint_id=rf.id)
           ORDER BY rf.id""").fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["title_paths"] = {r[0] for r in conn.execute(
            """SELECT ce.title_path FROM risk_fingerprint_rules l
               JOIN chunk_exclusions ce ON ce.id=l.exclusion_id
               WHERE l.fingerprint_id=?""", (item["id"],)) if r[0]}
        result.append(item)
    return result


def classify_incoming(conn, rel_path, chunks):
    """在脱敏后、正式发布前分类解析片段。返回 publish / quarantined / reported。

    同来源已存在的排除规则优先沿用（publish 后由 chunk_exclusions 过滤并走重切片校验）。
    仅精确命中风险指纹的片段进入 quarantine；其他相似情况只记录报告。
    """
    same_source_hashes = {r[0] for r in conn.execute(
        "SELECT content_hash FROM chunk_exclusions WHERE active=1 AND rel_path=?", (rel_path,))}
    fingerprints = _active_fingerprints(conn)
    by_hash = {fp["content_hash"]: fp for fp in fingerprints}
    by_normalized = {}
    for fp in fingerprints:
        by_normalized.setdefault(fp["normalized_hash"], fp)
    publish, quarantined, reported = [], [], []
    for chunk in chunks:
        text = sanitized_content(chunk.content)
        chash = sha256_text(text)
        norm = db.normalize_for_exclusion(text)
        nhash = sha256_text(norm)
        if chash in same_source_hashes:
            publish.append(chunk)
            continue
        exact = by_hash.get(chash)
        if exact is not None:
            quarantined.append({
                "content": text, "content_hash": chash, "normalized_hash": nhash,
                "matched_fingerprint_id": exact["id"], "match_type": "exact_risk_fingerprint",
                "title_path": chunk.title_path, "location": chunk.location,
                "reason": "完整正文精确命中已审批禁止跨文档复入的高风险指纹，暂存待审",
            })
            continue
        # 只报告，不阻断发布：空白归一化相同、部分重合、高重叠近似、同标题
        if norm:
            norm_bigrams = _bigrams(norm)
            for fp in fingerprints:
                match_type = ""
                old = db.normalize_for_exclusion(fp["normalized_content"] or "")
                if nhash == fp["normalized_hash"]:
                    match_type = "whitespace_only"
                elif old and len(old) >= 40 and len(norm) >= 40:
                    if old in norm or norm in old:
                        match_type = "partial_overlap"
                    else:
                        old_bg = _bigrams(old)
                        if old_bg and norm_bigrams:
                            overlap_old = len(old_bg & norm_bigrams) / len(old_bg)
                            overlap_new = len(old_bg & norm_bigrams) / len(norm_bigrams)
                            if overlap_old >= 0.6 and overlap_new >= 0.4:
                                match_type = "near"
                if not match_type and chunk.title_path and chunk.title_path in fp.get("title_paths", set()):
                    match_type = "same_title"
                if match_type:
                    reported.append({
                        "content": text, "content_hash": chash, "normalized_hash": nhash,
                        "matched_fingerprint_id": fp["id"], "match_type": match_type,
                        "title_path": chunk.title_path, "location": chunk.location,
                        "reason": f"与风险指纹 #{fp['id']} 存在 {match_type} 相似，仅提示复核，不自动改动",
                    })
        publish.append(chunk)
    return {"publish": publish, "quarantined": quarantined, "reported": reported}


def record_candidate(conn, *, rel_path, content_hash, normalized_hash, matched_fingerprint_id,
                     match_type, disposition, title_path="", location="", content="",
                     product="", version="", doc_type="", source_path="", source_sha256="",
                     file_type="", reason=""):
    db._require_transaction(conn)
    conn.execute(
        """INSERT INTO duplicate_review_candidates
           (rel_path,source_path,source_sha256,file_type,product,version,doc_type,title_path,location,
            content_hash,normalized_hash,content,matched_fingerprint_id,match_type,disposition,reason)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(rel_path,content_hash,matched_fingerprint_id,match_type) DO UPDATE SET
             source_path=excluded.source_path, source_sha256=excluded.source_sha256,
             file_type=excluded.file_type, product=excluded.product, version=excluded.version,
             doc_type=excluded.doc_type, title_path=excluded.title_path, location=excluded.location,
             normalized_hash=excluded.normalized_hash, content=excluded.content,
             reason=excluded.reason, updated_at=CURRENT_TIMESTAMP""",
        (rel_path, source_path, source_sha256, file_type, product, version, doc_type, title_path,
         location, content_hash, normalized_hash, content, matched_fingerprint_id, match_type,
         disposition, reason))


def mark_published(conn, rel_path, content_hash):
    """规则解除后正常发布的片段：把此前待审候选标记为规则失效后放行（保留审计）。"""
    conn.execute(
        """UPDATE duplicate_review_candidates
           SET disposition='rule_inactive', updated_at=CURRENT_TIMESTAMP,
               review_note=CASE WHEN review_note='' THEN '规则解除后随正常同步发布'
                                ELSE review_note END
           WHERE rel_path=? AND content_hash=? AND disposition='pending_review'""",
        (rel_path, content_hash))


def list_candidates(conn, disposition=None):
    sql = """SELECT id,rel_path,product,version,doc_type,title_path,location,content_hash,
                    matched_fingerprint_id,match_type,disposition,reason,reviewed_by,review_note,
                    created_at,updated_at FROM duplicate_review_candidates"""
    args = []
    if disposition:
        sql += " WHERE disposition=?"
        args.append(disposition)
    sql += " ORDER BY id"
    return [dict(r) for r in conn.execute(sql, args)]


def review_candidate(conn, candidate_id, decision, reviewer, note=""):
    """复核候选：rejected 拒绝放行；pending_review 保持待审；approved_for_publish 审批放行当前单条。

    审批放行只发布该条候选正文并追加片段；不解除风险指纹，不改变其他内容。
    """
    if decision not in ("rejected", "pending_review", "approved_for_publish"):
        raise ValueError("不支持的复核结论")
    note = sanitize(note or "")
    reviewer = sanitize(reviewer or "local-maintainer")
    with _tx(conn):
        row = conn.execute("SELECT * FROM duplicate_review_candidates WHERE id=?", (candidate_id,)).fetchone()
        if row is None:
            raise ValueError("候选不存在")
        if decision == "approved_for_publish":
            if row["disposition"] == "approved_published":
                return {"candidate_id": candidate_id, "disposition": "approved_published", "chunk_id": None}
            fid = conn.execute("SELECT id FROM files WHERE rel_path=?", (row["rel_path"],)).fetchone()
            if fid is None:
                if not row["source_path"] or not Path(row["source_path"]).is_file():
                    raise ValueError("缺少可核验的来源文件，无法审批发布")
                mtime = Path(row["source_path"]).stat().st_mtime
                fid = conn.execute(
                    """INSERT INTO files(rel_path,abs_path,file_type,doc_type,product,version,component,
                                         sha256,mtime,updated_at)
                       VALUES (?,?,?,?,?,?,'',?,?,CURRENT_TIMESTAMP) RETURNING id""",
                    (row["rel_path"], row["source_path"], row["file_type"] or "md", row["doc_type"] or "manual",
                     row["product"] or "AISIAM", row["version"] or "all", row["source_sha256"], mtime)).fetchone()[0]
            else:
                fid = fid[0]
            max_index = conn.execute(
                "SELECT coalesce(max(chunk_index), -1) FROM chunks WHERE file_id=?", (fid,)).fetchone()[0]
            chunk_id = db.insert_chunk(conn, fid, max_index + 1, row["content"],
                                       title_path=row["title_path"], location=row["location"])
            db.verify_exclusions_after_write(conn, fid, row["rel_path"])
            db.bump(conn, "index_version")
            conn.execute(
                """UPDATE duplicate_review_candidates
                   SET disposition='approved_published', reviewed_by=?, review_note=?, updated_at=CURRENT_TIMESTAMP
                   WHERE id=?""", (reviewer, note, candidate_id))
            return {"candidate_id": candidate_id, "disposition": "approved_published", "chunk_id": chunk_id}
        disposition = "rejected" if decision == "rejected" else "pending_review"
        conn.execute(
            """UPDATE duplicate_review_candidates SET disposition=?, reviewed_by=?, review_note=?,
               updated_at=CURRENT_TIMESTAMP WHERE id=?""", (disposition, reviewer, note, candidate_id))
        return {"candidate_id": candidate_id, "disposition": disposition, "chunk_id": None}


def _public_chunk(row):
    return {"id": row["id"], "rel_path": row["rel_path"], "product": row["product"],
            "version": row["version"], "doc_type": row["doc_type"], "title_path": row["title_path"],
            "location": row["location"], "content_hash": row["content_hash"]}


def scan_corpus(conn, sample_limit=30):
    """只读扫描当前有效语料与已隔离风险的重复情况；只报告，不改动任何可见性。"""
    where = """f.status='active' AND NOT EXISTS (
                 SELECT 1 FROM chunk_exclusions x WHERE x.active=1
                   AND x.rel_path=f.rel_path AND x.content_hash=c.content_hash)"""
    chunks = conn.execute(
        f"""SELECT c.id,c.content,c.content_hash,c.title_path,c.location,c.doc_type,
                   c.product,c.version,f.rel_path
            FROM chunks c JOIN files f ON f.id=c.file_id WHERE {where} ORDER BY c.id""").fetchall()
    fingerprints = _active_fingerprints(conn)
    fp_by_hash = {fp["content_hash"]: fp for fp in fingerprints}
    fp_by_norm = {}
    for fp in fingerprints:
        fp_by_norm.setdefault(fp["normalized_hash"], fp)
    exact_fp, whitespace_fp, near_fp, same_title_fp = [], [], [], []
    by_hash, by_norm = {}, {}
    title_map = {}
    for fp in fingerprints:
        lookups = conn.execute(
            """SELECT ce.title_path FROM risk_fingerprint_rules l JOIN chunk_exclusions ce ON ce.id=l.exclusion_id
               WHERE l.fingerprint_id=?""", (fp["id"],)).fetchall()
        title_map[fp["id"]] = {r[0] for r in lookups if r[0]}
    for row in chunks:
        text = row["content"] or ""
        norm = db.normalize_for_exclusion(text)
        nhash = sha256_text(norm)
        by_hash.setdefault(row["content_hash"], []).append(row)
        by_norm.setdefault(nhash, []).append(row)
        if row["content_hash"] in fp_by_hash:
            exact_fp.append(_public_chunk(row) | {"matched_fingerprint_id": fp_by_hash[row["content_hash"]]["id"]})
            continue
        fp = fp_by_norm.get(nhash)
        if fp:
            whitespace_fp.append(_public_chunk(row) | {"matched_fingerprint_id": fp["id"]})
        near_hit = False
        if len(norm) >= 40:
            norm_bg = _bigrams(norm)
            for candidate_fp in fingerprints:
                old = db.normalize_for_exclusion(candidate_fp["normalized_content"] or "")
                if not old or len(old) < 40 or candidate_fp["content_hash"] == row["content_hash"]:
                    continue
                old_bg = _bigrams(old)
                if not old_bg or not norm_bg:
                    continue
                overlap_old = len(old_bg & norm_bg) / len(old_bg)
                overlap_new = len(old_bg & norm_bg) / len(norm_bg)
                if old in norm or norm in old or (overlap_old >= 0.6 and overlap_new >= 0.4):
                    near_fp.append(_public_chunk(row) | {
                        "matched_fingerprint_id": candidate_fp["id"],
                        "match_type": "partial_overlap" if (old in norm or norm in old) else "near",
                        "overlap": round(max(overlap_old, overlap_new), 3)})
                    near_hit = True
                    break
        if not near_hit:
            for fp in fingerprints:
                if row["title_path"] in title_map.get(fp["id"], set()):
                    same_title_fp.append(_public_chunk(row) | {"matched_fingerprint_id": fp["id"]})
                    break
    exact_groups = []
    for h, rows in sorted(by_hash.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        if len(rows) > 1:
            versions = sorted({(r["product"], r["version"]) for r in rows})
            exact_groups.append({
                "content_hash": h, "count": len(rows),
                "cross_product_or_version": len(versions) > 1,
                "same_reason": "active 语料中存在相同正文哈希的多个片段，仅报告复核，不自动改动",
                "items": [_public_chunk(r) for r in rows[:sample_limit]],
            })
    whitespace_groups = []
    for nh, rows in sorted(by_norm.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        hashes = {r["content_hash"] for r in rows}
        if len(rows) > 1 and len(hashes) > 1:
            whitespace_groups.append({
                "normalized_hash": nh, "count": len(rows), "distinct_exact_hashes": len(hashes),
                "same_reason": "仅空白/大小写归一化后相同，精确正文不同，仅报告复核",
                "items": [_public_chunk(r) for r in rows[:sample_limit]],
            })
    duplicate_cross = [g for g in exact_groups if g["cross_product_or_version"]]
    return {
        "scanned_active_effective_chunks": len(chunks),
        "active_fingerprints": len(fingerprints),
        "exact_fingerprint_matches_in_active": exact_fp,
        "whitespace_only_matches_to_fingerprint": whitespace_fp,
        "near_or_partial_overlap_to_fingerprint": near_fp,
        "same_title_as_exclusion": same_title_fp,
        "existing_active_exact_duplicate_group_count": len(exact_groups),
        "existing_active_exact_duplicate_groups": exact_groups[:sample_limit],
        "existing_active_exact_duplicate_chunk_count": sum(g["count"] for g in exact_groups),
        "existing_active_cross_product_or_version_group_count": len(duplicate_cross),
        "existing_active_whitespace_duplicate_group_count": len(whitespace_groups),
        "existing_active_whitespace_duplicate_groups": whitespace_groups[:sample_limit],
        "note": "全部为只读扫描与报告；未自动改动任何现存重复、近似、同标题或跨版本候选。",
    }


def main():
    parser = argparse.ArgumentParser(description="跨文档高风险重复防护本地维护工具")
    parser.add_argument("--db", default=str(DB_PATH))
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("seed", help="从已审批来源排除规则登记风险指纹")
    scan_p = sub.add_parser("scan", help="只读扫描当前有效语料重复候选")
    scan_p.add_argument("--output", required=True, help="本地报告 JSON 路径（索引目录外）")
    list_p = sub.add_parser("candidates", help="列出复核候选")
    list_p.add_argument("--disposition")
    review_p = sub.add_parser("review", help="记录复核结论或审批放行单条候选")
    review_p.add_argument("candidate_id", type=int)
    review_p.add_argument("--decision", required=True,
                          choices=("rejected", "pending_review", "approved_for_publish"))
    review_p.add_argument("--reviewer", default="local-maintainer")
    review_p.add_argument("--note", default="")
    args = parser.parse_args()
    db_path = Path(args.db)
    conn = db.connect(db_path)
    try:
        if args.command == "seed":
            db.init_db(conn)
            result = seed_fingerprints(conn)
        elif args.command == "scan":
            report = scan_corpus(conn)
            out = Path(args.output)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            result = {k: (len(v) if isinstance(v, list) else v) for k, v in report.items()}
            result["output"] = str(out)
        elif args.command == "candidates":
            result = list_candidates(conn, args.disposition)
        else:
            result = review_candidate(conn, args.candidate_id, args.decision, args.reviewer, args.note)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        conn.close()


if __name__ == "__main__":
    main()

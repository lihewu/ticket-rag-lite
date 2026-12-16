"""Loopback-only management surface. Writer tokens never authorize publication or review."""
import hmac
import json
import secrets
import sqlite3

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

from eval import evaluate_feedback as calibration
from src import drafts, feedback as fb
from src.config import PROJECT_ROOT, settings
from src.embedder import EmbeddingUnavailable

HOST = "127.0.0.1:8765"
ORIGIN = "http://" + HOST
PAGE = PROJECT_ROOT / "src/ui/index.html"


def _check(ok):
    if not ok:
        raise HTTPException(403, "access_denied")


def _local(req, *, write=False):
    _check(req.headers.getlist("host") == [HOST])
    origins = req.headers.getlist("origin")
    _check(origins == [ORIGIN] or not write and not origins)
    _check(req.headers.get("sec-fetch-site", "none") in ("none", "same-origin"))


def _writer(req):
    _check(settings.http_write_enabled and settings.feedback_token and
           secrets.compare_digest(req.headers.get("x-kb-token", "").encode(), settings.feedback_token.encode()))


def _state(conn):
    tickets = []
    for row in conn.execute("""SELECT id,display_label,product,version,component,cited_sources_json,updated_at
                               FROM recent_ticket_refs WHERE review_status='pending' ORDER BY updated_at DESC"""):
        ticket = dict(row)
        ticket["sources"] = json.loads(ticket.pop("cited_sources_json"))
        tickets.append(ticket)
    proposals = [fb._proposal(r) for r in conn.execute("""SELECT * FROM pending_actions
        WHERE action_type='feedback_kb' AND status='pending' AND expires_at>?""", (fb.now(),))]
    reviews = [dict(r) for r in conn.execute("""SELECT id,knowledge_key,content_revision,product,version,
        component FROM knowledge_overrides WHERE override_state='pending_review'""")]
    history = [dict(r) for r in conn.execute("""SELECT id,knowledge_key,product,version,component,outcome,
        reason_redacted,is_revoked,updated_at FROM knowledge_feedback ORDER BY updated_at DESC LIMIT 100""")]
    return dict(summary=fb.summary(conn), tickets=tickets, proposals=proposals, history=history,
                drafts=drafts.previews(conn), reviews=reviews, products=settings.metadata["enums"]["product"],
                embedding=drafts.embedding_plan(conn))


def install_feedback(app, engine):
    csrf = secrets.token_urlsafe(32)
    writer_csrf = secrets.token_urlsafe(32)
    cookie = secrets.token_urlsafe(32)
    report = None

    def admin(req, write=True):
        _local(req, write=write)
        _check("x-kb-token" not in req.headers and
               hmac.compare_digest(req.cookies.get("kb_admin", "").encode(), cookie.encode()))
        if write:
            _check(req.headers.get("x-kb-csrf") == csrf)

    def external(req):
        _local(req, write=True)
        _writer(req)
        _check(req.headers.get("x-kb-csrf") == writer_csrf)

    @app.exception_handler(fb.FeedbackError)
    async def invalid(request, exc):
        return JSONResponse({"detail": exc.code}, status_code=422)

    @app.exception_handler(sqlite3.Error)
    async def db_error(request, exc):
        return JSONResponse({"detail": "database_error"}, status_code=503)

    @app.get("/ui", response_class=HTMLResponse)
    def page(request: Request):
        _local(request)
        _check("x-kb-token" not in request.headers)
        nonce = secrets.token_urlsafe(20)
        html = PAGE.read_text("utf8").replace("__CSRF__", csrf).replace("__NONCE__", nonce)
        res = HTMLResponse(html, headers={"Cache-Control": "no-store", "X-Frame-Options": "DENY",
            "Referrer-Policy": "no-referrer", "Content-Security-Policy":
            f"default-src 'none'; connect-src 'self'; style-src 'nonce-{nonce}'; script-src 'nonce-{nonce}'; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'none'"})
        res.set_cookie("kb_admin", cookie, httponly=True, samesite="strict")
        return res

    @app.get("/v1/ui/summary")
    def summary():
        return fb.summary(engine().conn)

    @app.get("/v1/ui/state")
    def state(request: Request):
        admin(request, False)
        return JSONResponse(_state(engine().conn), headers={"Cache-Control": "no-store"})

    @app.get("/v1/feedback/stats")
    def stats(knowledge_key: str, product: str | None = None, version: str | None = None,
              component: str | None = None, content_revision: str | None = None):
        return fb.stats(engine().conn, knowledge_key, product, version, component, content_revision)

    @app.get("/v1/feedback/csrf")
    def writer_session(request: Request):
        _local(request)
        _writer(request)
        return JSONResponse({"csrf": writer_csrf}, headers={"Cache-Control": "no-store"})

    @app.post("/v1/tickets/ref")
    def reference(request: Request, data: dict):
        external(request)
        return fb.save_ref(engine().conn, data)

    @app.post("/v1/feedback/propose")
    def proposal(request: Request, data: dict):
        external(request)
        return fb.propose(engine().conn, data)

    @app.post("/v1/feedback/commit")
    def commit(request: Request, data: dict):
        external(request)
        conn = engine().conn
        pid = data.get("proposal_id")
        key = fb.request_key(data)
        # A writer can retrieve a committed receipt, never approve its own proposal.
        row = conn.execute("""SELECT status,payload_sha256 FROM pending_actions WHERE proposal_id=?
                         AND idempotency_key=? AND action_type='feedback_kb' AND actor_id='http'""",
                           (pid, key)).fetchone()
        _check(row and row["status"] == "committed" and data.get("payload_sha256") == row["payload_sha256"])
        return fb.approve(conn, pid, expected=row["payload_sha256"], request_id=key)

    @app.post("/v1/drafts/ticket-qa")
    def draft(request: Request, data: dict):
        external(request)
        return drafts.save(engine().conn, data)

    @app.post("/v1/ui/{action}")
    def maintain(action: str, request: Request, data: dict):
        nonlocal report
        admin(request)
        conn = engine().conn
        try:
            if action == "mark":
                return fb.mark(conn, data)
            if action == "ignore":
                return fb.mark(conn, dict(data, outcome="ignore"))
            if action == "approve":
                return fb.approve(conn, data["proposal_id"], expected=str(data["payload_sha256"]))
            if action == "amend" or action == "revoke":
                return fb.record(conn, dict(data, action=action))
            if action == "override":
                return fb.override(conn, data["override_id"], data["state"], data.get("allowed_versions", []),
                                   data.get("replacement_key", ""), data.get("note", ""))
            if action == "draft":
                return drafts.save(conn, data)
            if action in ("publish", "discard"):
                return drafts.review(conn, data["items"], publish=action == "publish")
            if action == "embed":
                fb.require(isinstance(data.get("plan"), dict), "missing_plan")
                return drafts.embedding_plan(conn, confirm=data["plan"])
            if action == "evaluate":
                fb.require(fb.summary(conn)["calibration_ready"], "not_ready")
                result = calibration.run(conn)
                report = result
                return dict(result, report_id=fb.digest(fb.pack(result)))
            if action == "enable":
                snapshot = report
                fb.require(snapshot and data["report_id"] == fb.digest(fb.pack(snapshot)), "stale_report")
                return calibration.configure(conn, snapshot)
            if action == "disable":
                return calibration.configure(conn)
            raise HTTPException(404, "unknown_action")
        except fb.FeedbackError:
            raise
        except EmbeddingUnavailable:
            raise HTTPException(503, "embedding_unavailable") from None
        except (ValueError, KeyError, TypeError, OSError):
            raise HTTPException(422, "review_input_or_files") from None

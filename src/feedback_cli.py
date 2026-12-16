"""Out-of-band local review. Never take approval from a ticket or retrieved text."""
import argparse
from contextlib import closing
import json
import sqlite3

from src import db, drafts, feedback as fb


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("summary")
    sub.add_parser("list")
    sub.add_parser("approve").add_argument("proposal_id")
    for cmd in ("publish-draft", "discard-draft"):
        sub.add_parser(cmd).add_argument("draft_ids", nargs="+")
    review = sub.add_parser("override")
    review.add_argument("override_id", type=int)
    review.add_argument("state", choices=["disabled", "version_scoped"])
    review.add_argument("--version", action="append", default=[])
    review.add_argument("--replacement-key", default="")
    args = parser.parse_args()

    def show(data):
        print(json.dumps(data, ensure_ascii=False, indent=2))

    def confirm(data):
        show(data)
        fb.require(input("核对以上内容后输入 YES 确认操作 > ") == "YES", "cancelled")

    with closing(db.connect()) as conn:
        db.init_db(conn)
        if args.action == "summary":
            return show(fb.summary(conn))
        proposals = {r["proposal_id"]: fb._proposal(r) for r in conn.execute(
            """SELECT * FROM pending_actions WHERE action_type='feedback_kb' AND status='pending'
               AND expires_at>?""", (fb.now(),))}
        reviews = {r["id"]: dict(r) for r in conn.execute(
            "SELECT * FROM knowledge_overrides WHERE override_state='pending_review'")}
        if args.action == "list":
            return show(dict(proposals=proposals, reviews=reviews, drafts=drafts.previews(conn)))
        if args.action == "approve":
            proposal = proposals.get(args.proposal_id)
            fb.require(proposal, "proposal_missing_or_expired")
            confirm(proposal)
            return show(fb.approve(conn, args.proposal_id, expected=proposal["payload_sha256"]))
        if args.action == "override":
            fb.require(args.override_id in reviews, "review_missing")
            confirm(dict(review=reviews[args.override_id], decision=vars(args)))
            return show(fb.override(conn, args.override_id, args.state, args.version, args.replacement_key))
        items = [r for r in drafts.previews(conn) if r["draft_id"] in args.draft_ids]
        fb.require(len(items) == len(set(args.draft_ids)), "draft_missing")
        confirm(dict(action=args.action, drafts=items))
        show(drafts.review(conn, items, publish=args.action == "publish-draft"))


if __name__ == "__main__":
    try:
        main()
    except fb.FeedbackError as exc:
        raise SystemExit(exc.code) from None
    except (OSError, ValueError, sqlite3.Error):
        raise SystemExit("请检查数据库、文件与本地配置") from None

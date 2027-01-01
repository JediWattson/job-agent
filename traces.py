"""Local SQLite trace and preference logging for post-training datasets (enabled by default; disable via trace_logging=false or JOB_AGENT_TRACE=0)."""
import argparse
from contextlib import closing
from datetime import datetime
import json
import os
from pathlib import Path
import sqlite3

ROOT = Path(__file__).resolve().parent
DATA = ROOT / ".local"
DB_NAME = "traces.sqlite3"


def enabled(cfg=None):
    env = os.environ.get("JOB_AGENT_TRACE", "").strip().lower()
    if env in {"1", "true", "yes", "on"}:
        return True
    if env in {"0", "false", "no", "off"}:
        return False
    return bool((cfg or {}).get("trace_logging", True))


def db_path(data=DATA):
    return Path(data) / DB_NAME


def _connect(path):
    os.umask(0o077)
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS traces (
            id INTEGER PRIMARY KEY,
            at TEXT NOT NULL,
            task TEXT NOT NULL,
            model TEXT NOT NULL,
            adapter TEXT,
            request TEXT NOT NULL,
            response TEXT NOT NULL,
            parsed TEXT,
            status TEXT NOT NULL,
            meta TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS traces_task_status ON traces(task, status);
        CREATE TABLE IF NOT EXISTS feedback (
            id INTEGER PRIMARY KEY,
            at TEXT NOT NULL,
            trace_id INTEGER,
            task TEXT NOT NULL,
            outcome TEXT NOT NULL,
            payload TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS feedback_task_outcome ON feedback(task, outcome);
    """)
    return db


def _now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def log_call(cfg=None, data=DATA, *, task, model, adapter=None, request, response,
             parsed=None, status="ok", meta=None, force=False):
    if not force and not enabled(cfg):
        return None
    path = db_path(data)
    with closing(_connect(path)) as db, db:
        cur = db.execute(
            """INSERT INTO traces(at, task, model, adapter, request, response, parsed, status, meta)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                _now(),
                str(task),
                str(model),
                str(adapter) if adapter else None,
                json.dumps(request, ensure_ascii=False),
                str(response),
                json.dumps(parsed, ensure_ascii=False) if parsed is not None else None,
                str(status),
                json.dumps(meta or {}, ensure_ascii=False),
            ),
        )
        return cur.lastrowid


def log_feedback(cfg=None, data=DATA, *, task, outcome, payload, trace_id=None, force=False):
    if not force and not enabled(cfg):
        return None
    path = db_path(data)
    with closing(_connect(path)) as db, db:
        cur = db.execute(
            """INSERT INTO feedback(at, trace_id, task, outcome, payload)
               VALUES (?, ?, ?, ?, ?)""",
            (
                _now(),
                trace_id,
                str(task),
                str(outcome),
                json.dumps(payload, ensure_ascii=False),
            ),
        )
        return cur.lastrowid


def summary(data=DATA):
    path = db_path(data)
    if not path.exists():
        return {"traces": {}, "feedback": {}, "total_traces": 0, "total_feedback": 0}
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        traces_by = {}
        for task, status, count in db.execute(
            "SELECT task, status, COUNT(*) FROM traces GROUP BY task, status ORDER BY task, status"
        ):
            traces_by.setdefault(task, {})[status] = count
        feedback_by = {}
        for task, outcome, count in db.execute(
            "SELECT task, outcome, COUNT(*) FROM feedback GROUP BY task, outcome ORDER BY task, outcome"
        ):
            feedback_by.setdefault(task, {})[outcome] = count
    return {
        "traces": traces_by,
        "feedback": feedback_by,
        "total_traces": sum(sum(v.values()) for v in traces_by.values()),
        "total_feedback": sum(sum(v.values()) for v in feedback_by.values()),
    }


def export_sft(data=DATA, out_path=None, tasks=None, statuses=("ok",)):
    """Export traces as mlx_lm.lora chat JSONL records: {"messages": [...]}."""
    path = db_path(data)
    if not path.exists():
        return []
    records = []
    allowed_tasks = set(tasks) if tasks else None
    allowed_statuses = set(statuses)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        for task, status, req_raw, response in db.execute(
            "SELECT task, status, request, response FROM traces ORDER BY id"
        ):
            if allowed_tasks and task not in allowed_tasks:
                continue
            if status not in allowed_statuses:
                continue
            req = json.loads(req_raw)
            msgs = req.get("messages")
            if not isinstance(msgs, list) or not msgs or not response.strip():
                continue
            records.append({
                "messages": list(msgs) + [{"role": "assistant", "content": response}],
            })
    if out_path is not None:
        os.umask(0o077)
        target = Path(out_path)
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with target.open("w", encoding="utf-8") as handle:
            for item in records:
                handle.write(json.dumps(item, ensure_ascii=False) + "\n")
    return records


def export_curated_sft(data=DATA):
    """Export safe, feedback-curated SFT records from local traces and user feedback.

    - Dismissed verify_form false positives are repaired into clean {"issues":[]} targets.
    - Clean verify_form {"issues":[]} traces are deduplicated and refreshed with current VERIFY_SYSTEM.
    - Confirmed match_questions merges from user feedback become compact shortlist SFT pairs.
    Historical unconfirmed/false-positive verify_form error traces are never exported.
    """
    import browser
    import questions

    path = db_path(data)
    if not path.exists():
        return []
    records = []
    seen = set()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        dismissed_fields = set()
        merged_pairs = []
        for task, outcome, payload_raw in db.execute(
            "SELECT task, outcome, payload FROM feedback ORDER BY id"
        ):
            try:
                p = json.loads(payload_raw)
            except Exception:
                continue
            if task == "verify_form" and outcome == "dismissed":
                fld = str(p.get("field") or "").strip().lower()
                if fld:
                    dismissed_fields.add(fld)
            elif task == "match_questions" and outcome == "merged":
                sl = str(p.get("source_label") or "").strip()
                tl = str(p.get("target_label") or "").strip()
                if sl and tl and sl.lower() != tl.lower():
                    merged_pairs.append((
                        sl, str(p.get("source_description") or "").strip(),
                        tl, str(p.get("target_description") or "").strip(),
                    ))

        for sl, sd, tl, td in merged_pairs:
            key = ("merge", sl.lower(), tl.lower())
            if key in seen:
                continue
            seen.add(key)
            user_obj = {
                "known": [{"id": 1, "label": tl, "description": td, "kind": "choice", "options": ["Yes", "No"]}],
                "unanswered": [{"id": 2, "label": sl, "description": sd, "kind": "choice", "options": ["Yes", "No"]}],
            }
            user_s = json.dumps(user_obj, ensure_ascii=False)
            ans_s = json.dumps({
                "matches": [{"unanswered_id": 2, "known_id": 1, "reason": "Same question phrasing."}]
            }, separators=(",", ":"))
            records.append({
                "task": "match_questions",
                "tag": "trace_feedback_merge",
                "messages": [
                    {"role": "system", "content": questions.MATCH_SYSTEM},
                    {"role": "user", "content": user_s},
                    {"role": "assistant", "content": ans_s},
                ],
            })

        for at, task, status, req_raw, parsed_raw in db.execute(
            "SELECT at, task, status, request, parsed FROM traces WHERE task='verify_form' AND status='ok' ORDER BY id DESC"
        ):
            try:
                req = json.loads(req_raw)
                parsed = json.loads(parsed_raw) if parsed_raw else {}
                msgs = req.get("messages") or []
                user_obj = json.loads(msgs[1]["content"]) if len(msgs) >= 2 else None
            except Exception:
                continue
            if not isinstance(user_obj, dict) or not isinstance(user_obj.get("fields"), list):
                continue
            issues = parsed.get("issues") if isinstance(parsed, dict) else None
            if not isinstance(issues, list):
                continue
            # Export either genuinely clean audits or audits whose flagged field(s) were dismissed by the user.
            if issues:
                flagged = {str(it.get("field") or "").strip().lower() for it in issues if isinstance(it, dict)}
                if not flagged or not flagged.issubset(dismissed_fields):
                    continue
                tag = "trace_dismissed_repair"
            else:
                tag = "trace_clean_verify"
            clean_fields = [
                f for f in user_obj["fields"]
                if isinstance(f, dict) and not browser.CONTACT_FIELD_RE.search(str(f.get("label") or ""))
                and not browser.DATE_PART_LABEL_RE.search(str(f.get("label") or ""))
            ]
            if not clean_fields:
                continue
            reindexed = [{**f, "id": idx} for idx, f in enumerate(clean_fields, start=1)]
            fp = ("verify", tuple((f.get("label", ""), f.get("value", "")) for f in reindexed))
            if fp in seen:
                continue
            seen.add(fp)
            today_s = str(user_obj.get("today") or str(at)[:10])
            user_s = json.dumps({"today": today_s, "fields": reindexed}, ensure_ascii=False)
            records.append({
                "task": "verify_form",
                "tag": tag,
                "messages": [
                    {"role": "system", "content": browser.VERIFY_SYSTEM},
                    {"role": "user", "content": user_s},
                    {"role": "assistant", "content": '{"issues":[]}'},
                ],
            })
            if sum(1 for r in records if r["tag"] == "trace_clean_verify") >= 12 and tag == "trace_clean_verify":
                continue
    return records


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", default=str(DATA))
    subs = parser.add_subparsers(dest="action", required=True)
    subs.add_parser("summary")
    exp = subs.add_parser("export")
    exp.add_argument("--out", required=True)
    exp.add_argument("--tasks", nargs="*", default=None)
    exp.add_argument("--statuses", nargs="+", default=["ok"])
    args = parser.parse_args()
    data = Path(args.data_dir)
    if args.action == "summary":
        print(json.dumps(summary(data), indent=2))
    else:
        rows = export_sft(data, out_path=args.out, tasks=args.tasks, statuses=args.statuses)
        print(json.dumps({"exported": len(rows), "out": args.out}))


if __name__ == "__main__":
    main()

"""Keep an append-only application history independent of the listing cache."""
from contextlib import closing
from datetime import datetime
import json
import sqlite3

STAGES = ("saved", "drafted", "applied", "interview", "offer", "rejected", "withdrawn", "skipped")
LOCKED = frozenset(STAGES[2:])


def history(path, job_id=None):
    if not path.exists():
        return []
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='events'").fetchone():
            return []
        where, params = (" WHERE job_id=?", (job_id,)) if job_id else ("", ())
        rows = db.execute("SELECT * FROM events" + where + " ORDER BY seq DESC", params)
        return [dict(row) for row in rows]


def current(path):
    latest = {}
    for event in history(path):
        latest.setdefault(event["job_id"], event)
    return latest


def record(path, job, stage, note="", draft=None):
    if stage not in STAGES or not isinstance(note, str) or len(note) > 4000:
        raise ValueError("Invalid stage or note")
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS events(
            seq INTEGER PRIMARY KEY, job_id TEXT NOT NULL, stage TEXT NOT NULL,
            at TEXT NOT NULL, note TEXT NOT NULL, listing TEXT NOT NULL, draft TEXT)""")
        db.execute("CREATE INDEX IF NOT EXISTS event_job ON events(job_id, seq)")
        old = db.execute("SELECT stage,draft FROM events WHERE job_id=? ORDER BY seq DESC LIMIT 1",
                         (job["id"],)).fetchone()
        if draft is not None and old and old[0] in LOCKED:
            raise ValueError("Application already tracked. Mark saved to reopen it before drafting.")
        payload = json.dumps(draft) if draft is not None else (old[1] if old else None)
        if stage == "drafted" and not payload:
            raise ValueError("Generate a draft first")
        db.execute("""INSERT INTO events(job_id,stage,at,note,listing,draft) VALUES(?,?,?,?,?,?)""",
                   (job["id"], stage, datetime.now().astimezone().isoformat(timespec="seconds"),
                    note, json.dumps(job), payload))


def available(rows, events):
    return [j for j in rows if events.get(j["id"], {}).get("stage") not in LOCKED]

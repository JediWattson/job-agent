"""Refresh public boards explicitly. Model tools only see a read-only snapshot."""
import argparse
import json
import os
from pathlib import Path
import re
import sqlite3
import tomllib
from contextlib import closing

import boards

ROOT = Path(__file__).resolve().parent
DATA = ROOT / ".local"
DB = DATA / "jobs.sqlite3"


def settings():
    path = DATA / "config.toml"
    with (path if path.exists() else ROOT / "config.example.toml").open("rb") as f:
        cfg = tomllib.load(f)
    if not 1024 <= cfg["model"]["port"] <= 65535:
        raise ValueError("Invalid local port")
    for source, names in cfg["boards"].items():
        if source not in {"ashby", "greenhouse"} or not isinstance(names, list):
            raise ValueError("Expected a list of Ashby or Greenhouse boards")
        if any(not re.fullmatch("[a-zA-Z0-9_-]+", name) for name in names):
            raise ValueError("Use board names only")
    return cfg


def snapshot(path=DB):
    if not path.exists():
        return []
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return [json.loads(row[0]) for row in db.execute("SELECT data FROM jobs")]


def save(rows, path=DB):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, data TEXT NOT NULL)")
        db.execute("DELETE FROM jobs")
        db.executemany("INSERT OR REPLACE INTO jobs VALUES (?, ?)",
                       ((row["id"], json.dumps(row)) for row in rows))


def shortlist(rows, search):
    matches = (boards.rank(j, search) for j in rows if not j.get("stale"))
    return sorted(filter(None, matches), key=lambda j: (j["score"], j["date"], j["id"]), reverse=True)


def summary(job):
    return {k: job[k] for k in ("id", "company", "title", "location", "date", "pay", "pay_review", "hits", "url")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["refresh", "list", "draft"])
    parser.add_argument("id", nargs="?")
    parser.add_argument("--limit", type=int, default=10)
    args = parser.parse_args()
    os.umask(0o077)
    DATA.mkdir(exist_ok=True)
    cfg = settings()
    rows = snapshot()
    if args.action == "refresh":
        rows, errors = boards.refresh(rows, cfg["boards"])
        save(rows)
        print(f"{len(rows)} cached, {len(shortlist(rows, cfg['search']))} active matches")
        if errors:
            raise SystemExit("Unavailable boards excluded from matches: " + ", ".join(errors))
    elif args.action == "list":
        if not rows:
            raise SystemExit("Run ./jobs refresh first")
        for row in shortlist(rows, cfg["search"])[:args.limit]:
            print(json.dumps(summary(row), ensure_ascii=False))
    else:
        import subprocess
        import sys
        job = next((j for j in rows if j["id"] == args.id and not j.get("stale")), None)
        if not job:
            raise SystemExit("Choose an active listing ID from ./jobs list")
        resume = DATA / "resume.txt"
        if not resume.is_file():
            raise SystemExit("Add approved experience bullets to .local/resume.txt first")
        payload = dict(title=job["title"], company=job["company"], description=job["description"][:10000],
                       resume=resume.read_text())
        subprocess.run([sys.executable, str(ROOT / "inference.py")],
                       input=json.dumps(payload), text=True, check=True)


if __name__ == "__main__":
    main()

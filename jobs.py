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
import candidate
import tracking

ROOT = Path(__file__).resolve().parent
DATA = ROOT / ".local"
DB = DATA / "jobs.sqlite3"


def settings():
    path = DATA / "config.toml"
    with (path if path.exists() else ROOT / "config.example.toml").open("rb") as f:
        cfg = tomllib.load(f)
    override = DATA / "search.json"
    if override.exists():
        cfg["search"].update(json.loads(override.read_text()))
    cfg["model"].setdefault("name", "qwen35-9b")
    cfg["model"].setdefault("adapter_path", "")
    cfg["model"].setdefault("trace_logging", True)
    cfg["model"].setdefault("idle_seconds", 300)
    cfg["model"].setdefault("think", True)
    cfg["model"].setdefault("thinking_budget", 768)
    model_name = cfg["model"]["name"]
    if not isinstance(model_name, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", model_name):
        raise ValueError("Invalid model name")
    if not isinstance(cfg["model"]["adapter_path"], str):
        raise ValueError("Invalid adapter_path")
    if not 1024 <= cfg["model"]["port"] <= 65535:
        raise ValueError("Invalid local port")
    if not 0 <= int(cfg["model"]["idle_seconds"]) <= 86400:
        raise ValueError("Invalid model idle timeout")
    if not 64 <= int(cfg["model"]["thinking_budget"]) <= 8192:
        raise ValueError("Invalid model thinking budget")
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


def refresh():
    cfg = settings()
    rows, errors = boards.refresh(snapshot(), cfg["boards"])
    save(rows)
    return {"cached":len(rows), "matches":len(shortlist(rows, cfg["search"])), "errors":errors}


def lookup(job_id, active=True):
    job = next((j for j in snapshot() if j["id"] == job_id and not j.get("stale")), None)
    state = tracking.current(DB).get(job_id)
    if not active and not job and state:
        return json.loads(state["listing"])
    if not job:
        raise ValueError("Choose an active listing ID from ./jobs list")
    if active and state and state["stage"] in tracking.LOCKED:
        raise ValueError("Already tracked. Mark saved to reopen this listing.")
    return job


def draft_jobs(job_ids):
    import inference
    unique_ids = list(dict.fromkeys(job_ids))
    if not 1 <= len(unique_ids) <= 10:
        raise ValueError("Choose 1–10 listing IDs at a time")
    selected = [lookup(job_id) for job_id in unique_ids]
    bullets = candidate.experience(DATA)
    if not bullets:
        raise ValueError("Import a profile or add bullets to .local/resume.txt first")
    resume_text = "\n".join("- " + text for text in bullets)
    payloads = [
        dict(title=job["title"], company=job["company"],
             description=job["description"][:10000], resume=resume_text)
        for job in selected
    ]
    results = {}
    for job, (_, result) in zip(selected, inference.draft_batch(payloads, cfg=settings()["model"], data=DATA)):
        tracking.record(DB, job, "drafted", draft=result)
        results[job["id"]] = result
    return results


def draft(job_id):
    return draft_jobs([job_id])[job_id]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="action", required=True)
    for action in ("refresh", "doctor", "tracker", "start", "unload"):
        subs.add_parser(action)
    subs.add_parser("profile").add_argument("--import-pdf", metavar="PDF")
    listing = subs.add_parser("list")
    listing.add_argument("--limit", type=int, default=10)
    listing.add_argument("--all", action="store_true")
    subs.add_parser("draft").add_argument("ids", nargs="+")
    for action in ("fill", "history", "track"):
        item = subs.add_parser(action)
        item.add_argument("id")
        if action == "track":
            item.add_argument("stage", choices=tracking.STAGES)
            item.add_argument("--note", default="")
    args = parser.parse_args()
    os.umask(0o077)
    DATA.mkdir(exist_ok=True)
    if args.action == "start":
        import workspace
        workspace.serve()
    elif args.action == "unload":
        import inference
        print("Unloaded warm model" if inference.unload_server(DATA) else "No warm model running")
    elif args.action == "refresh":
        report = refresh()
        print(json.dumps(report))
        if report["errors"]:
            raise SystemExit(1)
    elif args.action == "profile":
        if args.import_pdf:
            candidate.import_pdf(DATA, args.import_pdf)
        print("Contact fields:", ", ".join(candidate.contact(DATA)) or "none")
        print("Experience bullets:", len(candidate.experience(DATA)))
        print(DATA / "profile.json", DATA / "resume.txt", sep="\n")
    elif args.action == "doctor":
        import importlib.metadata as metadata
        import subprocess
        import shutil
        import mlx.core as mx
        print("Project", ROOT)
        print("GPU", mx.device_info()["device_name"])
        for package in ("mlx", "mlx-lm", "playwright"):
            print(package, metadata.version(package))
        import inference
        import traces
        model_cfg = settings()["model"]
        model_name = inference.resolve_model(model_cfg)
        adapter = inference.resolve_adapter(model_cfg, data=DATA)
        model_dir = DATA / model_name
        index_file = model_dir / "model.safetensors.index.json"
        if index_file.is_file():
            weights = json.loads(index_file.read_text())["weight_map"]
            ok_weights = all((model_dir / f).is_file() for f in set(weights.values()))
        else:
            ok_weights = (model_dir / "model.safetensors").is_file()
        if not ok_weights:
            raise ValueError(f"Missing model files in {model_dir}. Run ./setup.sh")
        print("Model", model_name)
        if adapter:
            if not Path(adapter).is_dir():
                raise ValueError(f"Missing adapter directory: {adapter}")
            print("Adapter", adapter)
        print("Trace logging", "enabled" if traces.enabled(model_cfg) else "disabled")
        print("Warm server", "loaded" if inference.warm_status(model_cfg, DATA) else "stopped",
              f"(idle {model_cfg['idle_seconds']}s)")
        print("Hermes", subprocess.check_output(
            ["git", "-C", str(DATA / "hermes-src"), "describe", "--tags", "--match", "v*", "--exact-match"],
            text=True).strip())
        print("Chrome", "installed" if Path("/Applications/Google Chrome.app").exists() else "unavailable")
        print("PDF import", shutil.which("pdftotext") or "unavailable")
        print("Cached jobs", len(snapshot()))
        print("Manual refresh only")
    elif args.action == "list":
        rows = snapshot()
        if not rows:
            raise SystemExit("Run ./jobs refresh first")
        events = tracking.current(DB)
        matches = shortlist(rows, settings()["search"])
        if not args.all:
            matches = tracking.available(matches, events)
        for row in matches[:args.limit]:
            status = events.get(row["id"], {}).get("stage","new")
            print(json.dumps(dict(summary(row), status=status), ensure_ascii=False))
    elif args.action == "draft":
        results = draft_jobs(args.ids)
        output = next(iter(results.values())) if len(results) == 1 else results
        print(json.dumps(output, ensure_ascii=False, indent=2))
    elif args.action == "track":
        tracking.record(DB, lookup(args.id, active=False), args.stage, args.note)
        print(args.id, args.stage)
    elif args.action == "fill":
        import browser
        browser.review(lookup(args.id), candidate.contact(DATA), DATA / "answers.sqlite3",
                       resume_path=candidate.resume_file(DATA),
                       profile_dir=DATA / browser.CHROME_PROFILE_DIR)
        print("Status unchanged. Record a confirmed submission with ./jobs track", args.id, "applied")
    else:
        events = (tracking.history(DB, args.id) if args.action == "history"
                  else tracking.current(DB).values())
        for event in events:
            row = json.loads(event.pop("listing"))
            if args.action == "tracker":
                event.pop("draft")
            print(json.dumps(dict(event, title=row["title"], company=row["company"]), ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except ValueError as exc:
        raise SystemExit(str(exc))

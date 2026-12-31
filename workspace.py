"""Loopback-only interactive résumé, job selection and application questions."""
import base64
import errno
from datetime import datetime
from http.client import HTTPConnection, HTTPException
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import threading
from urllib.parse import urlsplit
import uuid

import browser
import candidate
import inference
import jobs
import questions
import tracking

ROOT, DATA = jobs.ROOT, jobs.DATA
PORT = 18321
HOST = f"127.0.0.1:{PORT}"
BASE = "http://" + HOST
LOCK = threading.Lock()
FILL = browser.FillSession(profile_dir=DATA / browser.CHROME_PROFILE_DIR)
COMPLETED_STAGES = frozenset(("applied", "interview", "offer", "rejected", "withdrawn"))


def write(path, content):
    temp = path.with_suffix(".new")
    temp.write_text(content)
    temp.replace(path)


def chrome_profile_info():
    return {"exists": (DATA / browser.CHROME_PROFILE_DIR).exists()}


def state():
    cfg = jobs.settings()["search"]
    shortlisted = jobs.shortlist(jobs.snapshot(), cfg)
    rows = tracking.available(shortlisted, tracking.current(jobs.DB))
    profile = candidate.contact(DATA)
    groups = bank().groups()
    return dict(profile=profile, resume="\n".join("- " + s for s in candidate.experience(DATA)),
                search=cfg, jobs=[jobs.summary(j) for j in rows], groups=groups,
                applications=applications(groups=groups, reopenable={j["id"] for j in shortlisted}),
                fill=FILL.status(), resume_file=candidate.resume_file_info(DATA),
                chrome_profile=chrome_profile_info())


def bank():
    return questions.Bank(DATA / "answers.sqlite3")


def fill_inputs(job_id):
    return (candidate.contact(DATA),
            [g for g in bank().groups({job_id}) if g["answer"]],
            candidate.resume_file(DATA))


def _enrich_verification(report, job_id):
    if not report or not job_id:
        return report
    by_label = {}
    for g in bank().groups({job_id}):
        for f in g.get("forms", ()):
            by_label[f["label"].lower()] = g
    profile = candidate.contact(DATA)
    rinfo = candidate.resume_file_info(DATA)
    for item in report.get("issues", ()):
        low = item["field"].lower()
        group = by_label.get(low)
        if group:
            item["group_id"] = group["id"]
            if not item.get("options") and group.get("options"):
                item["options"] = list(group["options"])
            if not item.get("value") and isinstance(group.get("answer"), str):
                item["suggested"] = group["answer"]
        ckey = item.get("contact_key")
        if ckey and not item.get("value") and profile.get(ckey):
            item["suggested"] = profile[ckey]
        if item.get("kind") == "file":
            item["resume_file"] = rinfo
    return report


def _save_resolved_answer(job_id, label, kind, value, contact_key=None, options=(), description="", required=False):
    if contact_key in {"first_name", "last_name", "email", "phone", "city", "country"}:
        with LOCK:
            path = DATA / "profile.json"
            saved = json.loads(path.read_text()) if path.exists() else {}
            saved[contact_key] = value
            write(path, json.dumps(saved, indent=2) + "\n")
        return "profile"
    if browser.DEMOGRAPHIC_LABEL.search(label) or browser.CONSENT_LABEL.search(label):
        return ""
    with LOCK:
        b = bank()
        existing = next(
            (g["id"] for g in b.groups({job_id})
             if any(f["label"].lower() == label.lower() for f in g.get("forms", ()))),
            None,
        )
        if existing is not None:
            b.save(existing, value)
            return "answers"
        job = jobs.lookup(job_id, active=False)
        q_kind = "choice" if (kind in {"radio", "select"} or options) else "text"
        q = questions.question(job, label, options=options, required=required, kind=q_kind, description=description)
        if not q:
            return ""
        gid = b.add(job, q)
        b.save(gid, value)
        return "answers"
    return ""


def applications(path=None, groups=(), reopenable=frozenset()):
    if path is None:
        path = jobs.DB
    answers_by_job = {}
    for group in groups:
        answer = group.get("answer")
        if answer is None:
            continue
        rendered = ", ".join(answer) if isinstance(answer, list) else str(answer)
        for form in group.get("forms", ()):
            answers_by_job.setdefault(form["job_id"], []).append(
                dict(label=form["label"], answer=rendered, evidence=group.get("evidence", "")))
    grouped = {}
    for event in tracking.history(path):
        item = grouped.get(event["job_id"])
        if item is None:
            listing = json.loads(event["listing"])
            draft = json.loads(event["draft"]) if event.get("draft") else None
            item = dict(
                job_id=event["job_id"], stage=event["stage"], at=event["at"], applied_at=event["at"],
                note="", company=listing.get("company", ""), title=listing.get("title", ""),
                location=listing.get("location", ""), pay=listing.get("pay", ""),
                url=listing.get("url", ""), description=listing.get("description", "")[:20000],
                draft=draft, answers=answers_by_job.get(event["job_id"], []),
                manual=event["job_id"].startswith("manual/"),
                reopenable=event["job_id"] in reopenable, history=[])
            grouped[event["job_id"]] = item
        item["history"].append(dict(stage=event["stage"], at=event["at"], note=event["note"]))
    completed = []
    for item in grouped.values():
        if item["stage"] not in COMPLETED_STAGES:
            continue
        streak = []
        for event in item["history"]:
            if event["stage"] not in COMPLETED_STAGES:
                break
            streak.append(event)
        applied_events = [e for e in streak if e["stage"] == "applied"]
        item["applied_at"] = (applied_events[-1] if applied_events else streak[-1])["at"]
        item["note"] = next((e["note"] for e in item["history"] if e["note"]), "")
        completed.append(item)
    return completed


def manual_application(body):
    company = str(body.get("company", "")).strip()
    title = str(body.get("title", "")).strip()
    if not company or not title:
        raise ValueError("Enter both company and job title")
    if len(company) > 200 or len(title) > 200:
        raise ValueError("Company and job title must be 200 characters or fewer")
    location = str(body.get("location", "")).strip()[:200]
    pay = str(body.get("pay", "")).strip()[:120]
    url = str(body.get("url", "")).strip()
    if url:
        parsed = urlsplit(url)
        if len(url) > 2000 or parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("Enter a valid http:// or https:// job link, or leave it blank")
    stage = str(body.get("stage", "applied")).strip() or "applied"
    if stage not in COMPLETED_STAGES:
        raise ValueError("Choose a valid application status")
    note = str(body.get("note", "")).strip()
    description = str(body.get("description", "")).strip()[:20000]
    job = dict(
        id=f"manual/custom/{uuid.uuid4().hex[:12]}",
        source="manual/custom",
        company=company,
        title=title,
        location=location,
        url=url,
        description=description,
        pay=pay,
        ceiling=0,
        date=datetime.now().astimezone().date().isoformat(),
    )
    tracking.record(jobs.DB, job, stage, note)


def save_profile(body):
    contact = body["profile"]
    resume = body["resume"].strip()
    cfg = body["search"]
    search = {key: cfg[key].strip() for key in ("roles", "regions", "skills", "exclude")}
    if not search["roles"]:
        raise ValueError("Enter at least one job title")
    search["remote"] = bool(cfg["remote"])
    with LOCK:
        if resume or any(contact.values()):
            if not inference.bullets(resume):
                raise ValueError("Include at least one experience line of 30–500 characters.")
            path = DATA / "profile.json"
            saved = json.loads(path.read_text()) if path.exists() else {}
            if "resume_facts" in body:
                facts = body["resume_facts"]
                if not isinstance(facts, dict) or not all(isinstance(v, str) for v in facts.values()):
                    raise ValueError("Invalid résumé facts")
                saved["resume_facts"] = facts
            saved.update({key: str(contact.get(key, "")).strip() for key in ("first_name", "last_name", "email", "phone", "city", "country")})
            write(path, json.dumps(saved, indent=2) + "\n")
            write(DATA / "resume.txt", resume + "\n")
        if body.get("resume_upload"):
            upload = body["resume_upload"]
            candidate.save_resume_file(DATA, upload["filename"], base64.b64decode(upload["data"], validate=True))
        write(DATA / "search.json", json.dumps(search, indent=2) + "\n")


def api(action, body):
    if action == "state":
        return state()
    if action == "extract":
        return candidate.parse_upload(body["filename"], base64.b64decode(body["data"], validate=True))
    if action == "profile":
        save_profile(body)
        return state()
    if action == "refresh":
        return jobs.refresh()
    if action == "scan":
        ids = set(body["ids"])
        if not 1 <= len(ids) <= 10:
            raise ValueError("Select 1–10 jobs at a time")
        rows = tracking.available(jobs.shortlist(jobs.snapshot(), jobs.settings()["search"]),
                                  tracking.current(jobs.DB))
        selected = [job for job in rows if job["id"] in ids]
        if len(selected) != len(ids):
            raise ValueError("Listing changed. Reload and reselect the jobs.")
        db = bank()
        errors, scanned = [], []
        for job, prompts, error in questions.scan(selected):
            if error:
                errors.append(job["company"] + " • " + job["title"] + " (" + error + ")")
            else:
                db.remember(job, prompts)
                scanned.append(job["id"])
        return dict(groups=db.groups(), errors=errors, scanned=scanned)
    if action == "answer":
        db = bank()
        db.save(int(body["id"]), body["answer"])
        groups = db.groups()
        shortlisted = jobs.shortlist(jobs.snapshot(), jobs.settings()["search"])
        return dict(groups=groups, applications=applications(
            groups=groups, reopenable={j["id"] for j in shortlisted}))
    if action == "match_questions":
        ids = set(body["ids"]) if body.get("ids") else None
        matches = questions.suggest_matches(
            bank().groups(), cfg=jobs.settings()["model"], job_ids=ids, data=DATA
        )
        return dict(matches=matches)
    if action == "merge_question":
        db = bank()
        db.merge(int(body["source"]), int(body["target"]))
        groups = db.groups()
        shortlisted = jobs.shortlist(jobs.snapshot(), jobs.settings()["search"])
        return dict(groups=groups, applications=applications(
            groups=groups, reopenable={j["id"] for j in shortlisted}))
    if action == "track":
        job_id = str(body["id"])
        stage = body["stage"]
        if stage == "saved" and job_id.startswith("manual/"):
            raise ValueError("Manual applications cannot be moved to Matches")
        tracking.record(jobs.DB, jobs.lookup(job_id, active=False), stage, str(body.get("note", "")).strip())
        return state()
    if action == "manual":
        manual_application(body)
        return state()
    if action == "resume_file_save":
        raw = base64.b64decode(body["data"], validate=True)
        return dict(resume_file=candidate.save_resume_file(DATA, body["filename"], raw))
    if action == "resume_file_delete":
        candidate.remove_resume_file(DATA)
        return dict(resume_file=None)
    if action == "chrome_profile_reset":
        fill_state = FILL.reset_profile()
        return dict(fill=fill_state, chrome_profile=chrome_profile_info())
    if action == "fill_open":
        job = jobs.lookup(str(body["id"]))
        values, groups, resume_path = fill_inputs(job["id"])
        fill_state = FILL.open(job, values, groups, resume_path=resume_path)
        return dict(fill=fill_state, chrome_profile=chrome_profile_info())
    if action == "fill_preview":
        current = FILL.status()
        if not current.get("active"):
            raise ValueError("Chrome window is closed. Click Fill in Chrome to open it again.")
        values, groups, resume_path = fill_inputs(current["job_id"])
        return dict(fill=FILL.preview(values, groups, resume_path=resume_path))
    if action == "fill_apply":
        contacts = body.get("contacts")
        answers = body.get("answers")
        actions = body.get("actions")
        if contacts is not None and (not isinstance(contacts, list) or not all(isinstance(x, str) for x in contacts)):
            raise ValueError("Invalid contact selection")
        if answers is not None and (not isinstance(answers, list) or not all(isinstance(x, str) for x in answers)):
            raise ValueError("Invalid answer selection")
        if actions is not None and (not isinstance(actions, list) or not all(isinstance(x, str) for x in actions)):
            raise ValueError("Invalid page action selection")
        completed, status = FILL.apply(
            str(body.get("token", "")), contacts=contacts, answers=answers,
            actions=actions, resume=bool(body.get("resume", False))
        )
        return dict(filled=completed, fill=status)
    if action == "fill_close":
        return dict(fill=FILL.close())
    if action == "fill_verify":
        report, status = FILL.audit(cfg=jobs.settings()["model"], data=DATA)
        _enrich_verification(report, status.get("job_id"))
        return dict(verification=report, fill=status)
    if action == "fill_resolve":
        current = FILL.status()
        if not current.get("active"):
            raise ValueError("Chrome window is closed. Click Fill in Chrome to open it again.")
        job_id = current["job_id"]
        label = str(body.get("field", "")).strip()
        if not label:
            raise ValueError("Missing field label")
        kind = str(body.get("kind", "text")).strip() or "text"
        val = str(body.get("value", "")).strip()
        save = bool(body.get("save", True))
        ckey = body.get("contact_key") or browser.contact_key_for_label(label)
        options = body.get("options") or []
        if not isinstance(options, list) or not all(isinstance(x, str) for x in options):
            raise ValueError("Invalid options")
        if kind not in {"checkbox", "file"} and not val:
            raise ValueError("Enter or choose an answer first.")
        resume_path = candidate.resume_file(DATA) if kind == "file" else None
        saved_where = ""
        if save and kind not in {"checkbox", "file", "combobox"}:
            saved_where = _save_resolved_answer(
                job_id, label, kind, val, contact_key=ckey, options=options,
                description=str(body.get("description", "")), required=bool(body.get("required", False)),
            )
        completed, _ = FILL.resolve_field(label, kind, val, contact_key=ckey, resume_path=resume_path)
        if save and kind == "combobox":
            saved_where = _save_resolved_answer(
                job_id, label, kind, val, contact_key=ckey, options=options,
                description=str(body.get("description", "")), required=bool(body.get("required", False)),
            )
        report, status = FILL.audit(cfg=jobs.settings()["model"], data=DATA)
        _enrich_verification(report, status.get("job_id"))
        return dict(
            resolved=completed, saved=saved_where, verification=report, fill=status,
            profile=candidate.contact(DATA), groups=bank().groups(),
        )
    raise ValueError("Unknown request")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, content, mime="application/json", status=200):
        if mime == "application/json":
            content = json.dumps(content).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control","no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'none'")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self):
        files = {"/":("index.html","text/html"), "/app.js":("app.js","text/javascript"),
                 "/app.css":("app.css","text/css")}
        path = urlsplit(self.path).path
        if self.headers.get("Host") != HOST or path not in files:
            return self.send({},status=404)
        filename, mime = files[path]
        self.send((ROOT / "web" / filename).read_bytes(), mime)

    def do_POST(self):
        if (self.headers.get("Host") != HOST or self.headers.get("Origin") != BASE
                or self.headers.get("Content-Type") != "application/json"
                or not self.path.startswith("/api/")):
            return self.send({},status=403)
        try:
            size = int(self.headers.get("Content-Length","0"))
            if not 0 < size <= 12_000_000:
                raise ValueError("Maximum file size is 8 MB")
            result = api(self.path[5:], json.loads(self.rfile.read(size)))
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            return self.send({"error":str(exc)},status=400)
        except Exception:
            return self.send({"error":"Local operation failed. Check the installed dependencies."},status=500)
        self.send(result)


def workspace_running():
    """Recognize this workspace without fetching private state or following redirects."""
    connection = HTTPConnection("127.0.0.1", PORT, timeout=2)
    try:
        connection.request("GET", "/")
        with connection.getresponse() as response:
            expected = (ROOT / "web" / "index.html").read_bytes()
            return response.status == 200 and response.read(len(expected) + 1) == expected
    except (HTTPException, OSError):
        return False
    finally:
        connection.close()


def serve():
    os.umask(0o077)
    try:
        server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError as exc:
        if exc.errno != errno.EADDRINUSE:
            raise
        if workspace_running():
            print(f"Job Agent is already running at {BASE}")
            return
        raise SystemExit(
            f"Port {PORT} is in use, but Job Agent could not verify the workspace. "
            f"Check the listener with lsof -nP -iTCP:{PORT} -sTCP:LISTEN"
        ) from None
    with server:
        print(f"Job Agent is running at {BASE}   ·   Ctrl+C to stop", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            FILL.close()

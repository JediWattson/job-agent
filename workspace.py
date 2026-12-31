"""Loopback-only interactive résumé, job selection and application questions."""
import base64
import errno
from http.client import HTTPConnection, HTTPException
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import threading
from urllib.parse import urlsplit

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


def write(path, content):
    temp = path.with_suffix(".new")
    temp.write_text(content)
    temp.replace(path)


def state():
    cfg = jobs.settings()["search"]
    rows = tracking.available(jobs.shortlist(jobs.snapshot(), cfg), tracking.current(jobs.DB))
    profile = candidate.contact(DATA)
    return dict(profile=profile, resume="\n".join("- " + s for s in candidate.experience(DATA)),
                search=cfg, jobs=[jobs.summary(j) for j in rows], groups=bank().groups())


def bank():
    return questions.Bank(DATA / "answers.sqlite3")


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
            saved.update({key: contact[key].strip() for key in ("first_name","last_name","email","phone")})
            write(path, json.dumps(saved, indent=2) + "\n")
            write(DATA / "resume.txt", resume + "\n")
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
        return dict(groups=db.groups())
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

"""Read public forms and group only compatible prompts. No model or submission API."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import re
import sqlite3
import unicodedata

import requests
import browser
import boards
import resume_facts


def clean(text):
    return " ".join(unicodedata.normalize("NFKC", str(text)).split()).strip(" *")


def norm(text):
    return clean(text).casefold().strip(" ?:.")


# Entire-label matches only. Do not fuzzy-match qualifications or yes/no answers.
ALIASES = {
    "linkedin": r"(?:your |please (?:provide|share) (?:your )?)?linkedin(?: profile)?(?: (?:url|link)| \(url\))?",
    "github": r"(?:your )?github(?: profile)?(?: url| link)?",
    "portfolio": r"(?:your )?portfolio(?: url| link)?",
    "legal name": r"legal name|full legal name",
    "preferred name": r"(?:your )?preferred first name",
    "us work eligibility": r"are you (?:currently )?(?:legally )?authorized to work in (?:the )?(?:u\.?s\.?a?|united states(?: of america)?)",
    "current or latest employer": r"(?:please provide the name of your |what is your )?current (?:\(or most recent\)|or most recent) (?:company|employer)",
}
SKIP = re.compile(r"\b(?:agree|agreement|consent|attest|certify|certification of|acknowledge|privacy|arbitration|"
                  r"i understand|i confirm|by checking this box|confirm receipt|signature|disability|disabilities|disabled|veteran|gender|race|ethnicity|"
                  r"ethnicities|sexual orientation|transgender|self.identif\w*|pronouns|demographic\w*|password|"
                  r"social security|ssn|bank account|passport|date of birth|captcha|whatsapp|sms)\b")
LOCAL = re.compile(r"\b(?:this|our|here|us at|join|why|previously|referred|referral|relocate|relocation|"
                   r"salary|pay|compensation|notice|start date|sponsor\w*|visa|authorized|authorised|"
                   r"eligible|authorization|country|government|conflict|reside|willing|commute)\b")


def question(job, label, options=(), required=False, kind="text", description=""):
    label = clean(label)
    text = norm(label)
    description = clean(description)[:2500]
    if not text or len(label) > 800 or SKIP.search(text):
        return
    if any(re.fullmatch(pat, text) for pat in browser.LABELS.values()):
        return
    if text in {"resume", "résumé", "cover letter", "resume/cv", "attach", "enter manually", "upload file"}:
        return
    values = list(dict.fromkeys(clean(x) for x in options if clean(x)))
    if len(values) > 150 or any(len(x) > 500 for x in values):
        return
    alias = next((name for name, pat in ALIASES.items() if re.fullmatch(pat, text)), None)
    if alias == "github" and "username" in norm(description):
        alias = "github username"
    if text in {"x", "twitter"} and "profile" in norm(description):
        alias = "x"
    company = norm(job["company"])
    scope = "all"
    if not alias:
        if re.fullmatch(r"how did you (?:hear|learn) about (?:this|the) (?:job|role|position|opportunity)", text):
            scope = job["source"]
        elif re.search(r"\b(?:sponsorship|sponsor|visa|work authorization|authorized to work)\b", text) and job.get("location"):
            # Keep the wording, employer and location. Never infer visa terms or geography.
            scope = job["source"] + "@" + norm(job["location"])
        elif LOCAL.search(text) or (company and company in text) or " at " in text:
            scope = job["id"]
    # A short field label can introduce entirely different writing prompts.
    identity = ("alias", alias) if alias else ("exact", text)
    if description and not alias:
        identity += (norm(description),)
    key = json.dumps([scope, identity, kind, sorted(values)], ensure_ascii=False)
    return dict(key=key, label=label, description=description, alias=alias, options=values, required=bool(required), kind=kind,
                scope=scope, location=job.get("location",""), job_id=job["id"], company=job["company"], title=job["title"])


def greenhouse(job):
    _, board, key = job["id"].split("/")
    if not re.fullmatch("[a-zA-Z0-9_-]+", board) or not key.isdigit():
        raise ValueError("Invalid board ID")
    response = requests.get(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{key}",
                            params={"questions":"true"}, timeout=(5, 15))
    response.raise_for_status()
    listing = response.json()
    if str(listing["id"]) != key:
        raise ValueError("Listing ID changed")
    prompts = []
    for item in listing["questions"]:
        fields = item.get("fields", [])
        if len(fields) != 1:
            continue
        field = fields[0]
        kind = {"input_text":"text", "textarea":"text", "multi_value_single_select":"choice",
                "multi_value_multi_select":"multi"}.get(field["type"])
        if not kind:
            continue
        options = [v["label"] for v in field.get("values") or []]
        if kind in {"choice", "multi"} and not options:
            continue
        prompts.append(question(job, item["label"], options, item.get("required"), kind,
                                boards.plain(item.get("description") or "")))
    return [q for q in prompts if q]


def ashby_fields(page):
    return page.locator("label").evaluate_all("""labels => labels.flatMap(label => {
        const el = label.control;
        if (!label.getClientRects().length) return [];
        if (el && ['radio','checkbox','file','hidden'].includes(el.type)) return [];
        const group = label.parentElement;
        const options = el?.options ? Array.from(el.options).filter(x=>x.value).map(x=>x.text)
            : Array.from(group.querySelectorAll('button[type=button]')).map(x=>x.innerText.trim()).filter(Boolean);
        const yesNo = options.length===2 && options.includes('Yes') && options.includes('No');
        if (!el && !yesNo && !group.querySelector('input,textarea,[role=combobox]')) return [];
        const description = group.querySelector(':scope > .ashby-application-form-question-description');
        const help = (el?.getAttribute('aria-describedby') || '').split(' ')
            .map(id => document.getElementById(id)?.innerText).filter(Boolean).join(' ');
        return [{label:label.innerText,description:description?.innerText || help,
                 required:!!el?.required || label.className.includes('_required_'),
                 options:el?.options||yesNo ? options:[]}];
    })""")


def ashby(job):
    from playwright.sync_api import sync_playwright
    if not browser.verified(job["url"], job["id"]):
        raise ValueError("Unsupported application URL")
    with sync_playwright() as pw:
        chrome = pw.chromium.launch(channel="chrome")
        try:
            page = chrome.new_page(accept_downloads=False)
            page.goto(job["url"], wait_until="domcontentloaded", timeout=25000)
            page.locator('input[type=email], #_systemfield_name').first.wait_for(timeout=12000)
            if not browser.verified(page.url, job["id"]):
                raise ValueError("Unexpected redirect")
            fields = ashby_fields(page)
        finally:
            chrome.close()
    return [q for f in fields if (q := question(job, **f, kind="choice" if f["options"] else "text"))]


def scan(jobs):
    def read(job):
        try:
            return job, (greenhouse(job) if job["id"].startswith("greenhouse/") else ashby(job)), None
        except Exception as exc:
            return job, [], type(exc).__name__

    # Avoid launching several Chrome instances on a 16 GB machine.
    green = [j for j in jobs if j["id"].startswith("greenhouse/")]
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(read, green))
    results.extend(read(j) for j in jobs if j not in green)
    return results


class Bank:
    def __init__(self, path):
        self.path = path
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS prompts (
                  id INTEGER PRIMARY KEY, identity TEXT UNIQUE NOT NULL,
                  question TEXT NOT NULL, answer TEXT);
                CREATE TABLE IF NOT EXISTS suppressed (
                  prompt INTEGER PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS forms (
                  job TEXT NOT NULL, prompt INTEGER NOT NULL, data TEXT NOT NULL,
                  PRIMARY KEY(job,prompt));
            """)

    def remember(self, job, prompts):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DELETE FROM forms WHERE job=?", (job["id"],))
            for q in prompts:
                db.execute("INSERT OR IGNORE INTO prompts(identity,question) VALUES (?,?)",
                           (q["key"], json.dumps(q)))
                db.execute("""INSERT OR REPLACE INTO forms(job,prompt,data)
                              SELECT ?,id,? FROM prompts WHERE identity=?""",
                           (job["id"], json.dumps(q), q["key"]))

    def save(self, number, value):
        with closing(sqlite3.connect(self.path)) as db, db:
            row = db.execute("SELECT question FROM prompts WHERE id=?", (number,)).fetchone()
            if not row:
                raise ValueError("Unknown question")
            q = json.loads(row[0])
            values = q["options"]
            if value is not None and q["kind"] == "multi":
                if (not isinstance(value, list) or not value or any(v not in values for v in value)
                        or len(value) != len(set(value))):
                    raise ValueError("Choose one or more distinct listed options")
                value = json.dumps(value)
            elif value is not None:
                if not isinstance(value, str) or not value.strip() or len(value) > 6000:
                    raise ValueError("Provide an answer of 1–6000 characters")
                value = value.strip()
                if values and value not in values:
                    raise ValueError("Select a listed choice")
            if value is None:
                db.execute("INSERT OR IGNORE INTO suppressed(prompt) VALUES (?)", (number,))
            else:
                db.execute("DELETE FROM suppressed WHERE prompt=?", (number,))
            db.execute("UPDATE prompts SET answer=? WHERE id=?", (value, number))

    def groups(self, ids=None):
        with closing(sqlite3.connect(self.path)) as db:
            result = {}
            for number, data, answer in db.execute("""
                  SELECT p.id,f.data,p.answer FROM prompts p JOIN forms f ON p.id=f.prompt
                  ORDER BY p.id"""):
                q = json.loads(data)
                if ids is not None and q["job_id"] not in ids:
                    continue
                result.setdefault(number, dict(id=number, answer=answer, forms=[]))["forms"].append(q)
            if ids is None:
                for number, data, answer in db.execute("SELECT id,question,answer FROM prompts WHERE answer IS NOT NULL"):
                    result.setdefault(number, dict(id=number, answer=answer, forms=[json.loads(data)]))
            suppressed = {r[0] for r in db.execute("SELECT prompt FROM suppressed")}
            path = self.path.parent / "profile.json"
            profile = json.loads(path.read_text()) if path.exists() else {}
            for number, group in result.items():
                if group["answer"] is not None and group["forms"][0]["kind"] == "multi":
                    group["answer"] = json.loads(group["answer"])
                if number in suppressed:
                    group["suppressed"] = True
                resume_facts.apply(group, profile)
            return sorted(result.values(), key=lambda g: -len(g["forms"]))

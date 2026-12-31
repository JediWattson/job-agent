"""Read public forms, group compatible prompts, and suggest optional local matches."""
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
_LINK_PREFIX = (
    r"(?:(?:your |please (?:provide|share|enter) (?:a )?(?:(?:link|url) (?:to|for) )?(?:your )?)"
    r"|(?:(?:a )?(?:link|url) (?:to|for) (?:your )?))?"
)
ALIASES = {
    "linkedin": _LINK_PREFIX + r"linkedin(?: profile)?(?: (?:url|link)| \(url\))?",
    "github username": r"(?:your |please (?:provide|share|enter) (?:your )?)?github (?:username|handle)",
    "github": _LINK_PREFIX + r"github(?: profile)?(?: (?:url|link)| \(url\))?",
    "portfolio": (
        _LINK_PREFIX
        + r"(?:(?:personal |portfolio )?website|portfolio(?: / (?:personal )?website| website)?|"
        r"website / portfolio|personal site)(?: (?:url|link)| \(url\))?"
    ),
    "x": (
        _LINK_PREFIX
        + r"(?:x|twitter|x \(twitter\)|twitter \(x\)|x ?/ ?twitter|twitter ?/ ?x) "
        r"(?:profile|url|link|profile url|profile link)"
    ),
    "legal name": r"legal name|full legal name",
    "preferred name": r"(?:your )?preferred first name",
    "us work eligibility": r"are you (?:currently )?(?:legally )?authorized to work in (?:the )?(?:u\.?s\.?a?|united states(?: of america)?)",
    "current or latest employer": r"(?:please provide the name of your |what is your )?current (?:\(or most recent\)|or most recent) (?:company|employer)",
    "current employer": r"(?:what is your |please provide (?:the name of )?your )?current (?:company|employer)(?: \(if applicable\))?",
    "country of residence": r"(?:what |in which )?country (?:are you (?:currently )?based in|do you (?:currently )?(?:live|reside) in)|(?:your )?country of residence",
}
SKIP = re.compile(r"\b(?:agree|agreement|consent|attest|certify|certification of|acknowledge|privacy|arbitration|"
                  r"i understand|i confirm|by checking this box|confirm receipt|signature|disability|disabilities|disabled|veteran|gender|race|ethnicity|"
                  r"ethnicities|sexual orientation|transgender|self.identif\w*|pronouns|demographic\w*|password|"
                  r"social security|ssn|bank account|passport|date of birth|captcha|whatsapp|sms)\b")
LOCAL = re.compile(r"\b(?:this|our|here|us at|join|why|previously|referred|referral|relocate|relocation|"
                   r"salary|pay|compensation|notice|start date|sponsor\w*|visa|authorized|authorised|"
                   r"eligible|authorization|country|government|conflict|reside|willing|commute)\b")
UNSAFE_MATCH = re.compile(
    r"\b(?:sponsorship|sponsor|visa|authoriz\w*|authorised|citizen\w*|resident of|"
    r"eligible|eligibility|government|conflict|worked (?:for|at) .* before|"
    r"referred|referral|salary|pay|compensation|notice|start date|"
    r"relocate|relocation|commute|why)\b"
)
MATCH_SYSTEM = """You compare blank job application field labels to find exact duplicates.
Input JSON has "known" questions (already answered) and "unanswered" questions.
Match an unanswered question to a known question ONLY when both ask for the exact same reusable
link, identifier, location, or general statement across any employer.
Do NOT match if one asks for a URL and the other asks for a username, if one asks about a specific
project/story and the other is general, or if there is any doubt.
Return only one JSON object:
{"matches": [{"unanswered_id": integer, "known_id": integer, "reason": "3-8 word explanation"}]}"""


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
    desc_norm = norm(description)
    alias = next((name for name, pat in ALIASES.items() if re.fullmatch(pat, text)), None)
    if alias == "github" and re.search(r"\b(?:username|handle)\b", desc_norm):
        alias = "github username"
    if text in {"x", "twitter", "x / twitter", "twitter / x"} and re.search(
            r"\b(?:profile|link|url|handle)\b", desc_norm):
        alias = "x"
    if (not alias and text == "location" and re.search(r"\bcountry\b", desc_norm)
            and not re.search(r"\b(?:city|state)\b", desc_norm)):
        alias = "country of residence"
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
        const radios = Array.from(group.querySelectorAll('input[type=radio]')).map(r => {
            const lbl = (r.labels && r.labels[0]) || (r.id && group.querySelector(`label[for="${CSS.escape(r.id)}"]`));
            return (lbl?.innerText || '').trim();
        }).filter(Boolean);
        const buttons = Array.from(group.querySelectorAll('button[type=button]')).map(x=>x.innerText.trim()).filter(Boolean);
        const yesNo = !radios.length && buttons.length===2 && buttons.includes('Yes') && buttons.includes('No');
        const options = el?.options ? Array.from(el.options).filter(x=>x.value).map(x=>x.text)
            : radios.length>=2 ? radios : yesNo ? buttons : [];
        if (!el && !options.length && !group.querySelector('input,textarea,[role=combobox]')) return [];
        const description = group.querySelector(':scope > .ashby-application-form-question-description');
        const help = (el?.getAttribute('aria-describedby') || '').split(' ')
            .map(id => document.getElementById(id)?.innerText).filter(Boolean).join(' ');
        return [{label:label.innerText,description:description?.innerText || help,
                 required:!!el?.required || label.className.includes('_required_'),
                 options}];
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
                CREATE TABLE IF NOT EXISTS aliases (
                  identity TEXT PRIMARY KEY, target INTEGER NOT NULL);
            """)
            self._reconcile(db)

    def _reconcile(self, db):
        rows = db.execute("SELECT id, identity, question, answer FROM prompts ORDER BY id").fetchall()
        if not rows:
            return
        buckets = {}
        for pid, old_key, q_raw, answer in rows:
            q = json.loads(q_raw)
            stub = dict(id=q["job_id"], source="/".join(q["job_id"].split("/")[:2]),
                        company=q["company"], title=q["title"], location=q.get("location", ""))
            fresh = question(stub, q["label"], q["options"], q["required"], q["kind"], q.get("description", ""))
            new_key = fresh["key"] if fresh else old_key
            buckets.setdefault(new_key, []).append((pid, old_key, q, fresh, answer))
        if all(len(b) == 1 and b[0][1] == k for k, b in buckets.items()):
            return
        for new_key, bucket in buckets.items():
            keeper = next((item for item in bucket if item[1] == new_key), bucket[0])
            keeper_id, keeper_old_key, _, keeper_fresh, keeper_answer = keeper
            merged_all = True
            for pid, _, _, fresh, answer in bucket:
                if pid == keeper_id:
                    continue
                if keeper_answer is not None and answer is not None and keeper_answer != answer:
                    merged_all = False
                    continue
                if keeper_answer is None and answer is not None:
                    keeper_answer = answer
                    db.execute("UPDATE prompts SET answer=? WHERE id=?", (answer, keeper_id))
                    db.execute("DELETE FROM suppressed WHERE prompt=?", (keeper_id,))
                for f_job, f_raw in db.execute("SELECT job, data FROM forms WHERE prompt=?", (pid,)).fetchall():
                    fq = json.loads(f_raw)
                    if fresh:
                        fq.update(key=fresh["key"], alias=fresh["alias"] or fq.get("alias"), scope=fresh["scope"])
                    db.execute("INSERT OR IGNORE INTO forms(job,prompt,data) VALUES (?,?,?)",
                               (f_job, keeper_id, json.dumps(fq)))
                db.execute("DELETE FROM forms WHERE prompt=?", (pid,))
                db.execute("UPDATE aliases SET target=? WHERE target=?", (keeper_id, pid))
                db.execute("DELETE FROM suppressed WHERE prompt=?", (pid,))
                db.execute("DELETE FROM prompts WHERE id=?", (pid,))
            if keeper_fresh and (keeper_old_key != new_key or len(bucket) > 1):
                if keeper_old_key != new_key and merged_all:
                    db.execute("UPDATE prompts SET identity=?, question=? WHERE id=?",
                               (new_key, json.dumps(keeper_fresh), keeper_id))
                for f_job, f_raw in db.execute("SELECT job, data FROM forms WHERE prompt=?", (keeper_id,)).fetchall():
                    fq = json.loads(f_raw)
                    fq.update(key=keeper_fresh["key"], alias=keeper_fresh["alias"] or fq.get("alias"),
                              scope=keeper_fresh["scope"])
                    db.execute("UPDATE forms SET data=? WHERE job=? AND prompt=?",
                               (json.dumps(fq), f_job, keeper_id))

    def remember(self, job, prompts):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DELETE FROM forms WHERE job=?", (job["id"],))
            for q in prompts:
                alias_row = db.execute(
                    "SELECT p.id, p.question FROM aliases a JOIN prompts p ON p.id=a.target WHERE a.identity=?",
                    (q["key"],),
                ).fetchone()
                if alias_row:
                    target_id, target_raw = alias_row
                    tq = json.loads(target_raw)
                    stored = dict(q, alias=q.get("alias") or tq.get("alias"))
                    db.execute("INSERT OR REPLACE INTO forms(job,prompt,data) VALUES (?,?,?)",
                               (job["id"], target_id, json.dumps(stored)))
                    continue
                db.execute("INSERT OR IGNORE INTO prompts(identity,question) VALUES (?,?)",
                           (q["key"], json.dumps(q)))
                db.execute("""INSERT OR REPLACE INTO forms(job,prompt,data)
                              SELECT ?,id,? FROM prompts WHERE identity=?""",
                           (job["id"], json.dumps(q), q["key"]))

    def add(self, job, q):
        """Record a single prompt for a job without removing other prompts on the form."""
        with closing(sqlite3.connect(self.path)) as db, db:
            alias_row = db.execute(
                "SELECT p.id, p.question FROM aliases a JOIN prompts p ON p.id=a.target WHERE a.identity=?",
                (q["key"],),
            ).fetchone()
            if alias_row:
                target_id, target_raw = alias_row
                tq = json.loads(target_raw)
                stored = dict(q, alias=q.get("alias") or tq.get("alias"))
                db.execute("INSERT OR REPLACE INTO forms(job,prompt,data) VALUES (?,?,?)",
                           (job["id"], target_id, json.dumps(stored)))
                return target_id
            db.execute("INSERT OR IGNORE INTO prompts(identity,question) VALUES (?,?)",
                       (q["key"], json.dumps(q)))
            row = db.execute("SELECT id FROM prompts WHERE identity=?", (q["key"],)).fetchone()
            db.execute("INSERT OR REPLACE INTO forms(job,prompt,data) VALUES (?,?,?)",
                       (job["id"], row[0], json.dumps(q)))
            return row[0]

    def merge(self, source_id, target_id):
        if source_id == target_id:
            raise ValueError("Choose two distinct questions")
        with closing(sqlite3.connect(self.path)) as db, db:
            src = db.execute("SELECT identity, question, answer FROM prompts WHERE id=?", (source_id,)).fetchone()
            dst = db.execute("SELECT identity, question, answer FROM prompts WHERE id=?", (target_id,)).fetchone()
            if not src or not dst:
                raise ValueError("Unknown question")
            sq, dq = json.loads(src[1]), json.loads(dst[1])
            if sq["kind"] != dq["kind"] or sorted(sq["options"]) != sorted(dq["options"]):
                raise ValueError("Only compatible question types and options can be merged")
            src_jobs = {r[0] for r in db.execute("SELECT job FROM forms WHERE prompt=?", (source_id,))}
            dst_jobs = {r[0] for r in db.execute("SELECT job FROM forms WHERE prompt=?", (target_id,))}
            if src_jobs & dst_jobs:
                raise ValueError("Both questions appear on the same application form")
            if dst[2] is None and src[2] is not None:
                db.execute("UPDATE prompts SET answer=? WHERE id=?", (src[2], target_id))
                db.execute("DELETE FROM suppressed WHERE prompt=?", (target_id,))
            for f_job, f_raw in db.execute("SELECT job, data FROM forms WHERE prompt=?", (source_id,)).fetchall():
                fq = json.loads(f_raw)
                if dq.get("alias") and not fq.get("alias"):
                    fq["alias"] = dq["alias"]
                db.execute("INSERT OR REPLACE INTO forms(job,prompt,data) VALUES (?,?,?)",
                           (f_job, target_id, json.dumps(fq)))
            db.execute("DELETE FROM forms WHERE prompt=?", (source_id,))
            db.execute("INSERT OR REPLACE INTO aliases(identity,target) VALUES (?,?)", (src[0], target_id))
            db.execute("UPDATE aliases SET target=? WHERE target=?", (target_id, source_id))
            db.execute("DELETE FROM suppressed WHERE prompt=?", (source_id,))
            db.execute("DELETE FROM prompts WHERE id=?", (source_id,))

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
                alias = q.get("alias")
                if alias in {"github", "github username"} and re.search(r"\b(?:linkedin|twitter|x)\.com\b", value, re.I):
                    raise ValueError("That looks like a LinkedIn or X link, not a GitHub profile.")
                if alias == "linkedin" and re.search(r"\b(?:github|twitter|x)\.com\b", value, re.I):
                    raise ValueError("That looks like a GitHub or X link, not a LinkedIn profile.")
                if alias == "x" and re.search(r"\b(?:linkedin|github)\.com\b", value, re.I):
                    raise ValueError("That looks like a LinkedIn or GitHub link, not an X profile.")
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


def match_eligible(group):
    q = group["forms"][0]
    if q["kind"] != "text" or q["options"]:
        return False
    combined = norm(q["label"] + " " + q.get("description", ""))
    if UNSAFE_MATCH.search(combined) or re.search(r"\bhear about\b", combined):
        return False
    if any(norm(f["company"]) and norm(f["company"]) in combined for f in group["forms"]):
        return False
    return True


def suggest_matches(groups, cfg=None, job_ids=None, data=None):
    import inference

    known = {
        g["id"]: g for g in groups
        if g.get("answer") is not None and match_eligible(g)
    }
    unanswered = {
        g["id"]: g for g in groups
        if g.get("answer") is None and match_eligible(g)
        and (job_ids is None or any(f["job_id"] in job_ids for f in g["forms"]))
    }
    if not known or not unanswered:
        return []
    cfg = cfg or {}
    port = int(cfg.get("port", inference.DEFAULT_PORT))
    data_dir = data or inference.DATA
    prompt_payload = {
        "known": [
            {"id": gid, "label": g["forms"][0]["label"], "description": g["forms"][0].get("description", "")[:300]}
            for gid, g in list(known.items())[:40]
        ],
        "unanswered": [
            {"id": gid, "label": g["forms"][0]["label"], "description": g["forms"][0].get("description", "")[:300]}
            for gid, g in list(unanswered.items())[:25]
        ],
    }
    with inference.session(cfg, data=data_dir) as (_, token):
        status, body = inference._request(port, "POST", "/v1/chat/completions", token, payload={
            "model": "default_model",
            "messages": [
                {"role": "system", "content": MATCH_SYSTEM},
                {"role": "user", "content": json.dumps(prompt_payload, ensure_ascii=False)},
            ],
            "max_tokens": 512,
            "temperature": 0.0,
            "chat_template_kwargs": {"enable_thinking": False},
        }, timeout=120)
    if status != 200 or not isinstance(body, dict):
        raise RuntimeError("Local model request failed")
    raw = body["choices"][0]["message"].get("content") or ""
    parsed = inference.parse_json_object(raw)
    suggestions = []
    seen = set()
    for item in parsed.get("matches") or ():
        if not isinstance(item, dict):
            continue
        uid, kid = item.get("unanswered_id"), item.get("known_id")
        if type(uid) is not int or type(kid) is not int or uid in seen:
            continue
        if uid not in unanswered or kid not in known:
            continue
        u_group, k_group = unanswered[uid], known[kid]
        if {f["job_id"] for f in u_group["forms"]} & {f["job_id"] for f in k_group["forms"]}:
            continue
        seen.add(uid)
        suggestions.append({
            "unanswered_id": uid,
            "known_id": kid,
            "known_label": k_group["forms"][0]["label"],
            "answer": k_group["answer"],
            "reason": clean(item.get("reason") or "Same question")[:120],
        })
    return suggestions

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
import traces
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


def runtime_status():
    cfg = jobs.settings()["model"]
    warm = False
    try:
        warm = bool(inference.warm_status(cfg, data=DATA))
    except Exception:
        warm = False
    try:
        tsum = traces.summary(DATA)
    except Exception:
        tsum = {"total_traces": 0, "total_feedback": 0}
    adapter_raw = str(cfg.get("adapter_path") or "").strip()
    adapter_name = os.path.basename(adapter_raw.rstrip("/")) if adapter_raw else ""
    return {
        "model": str(cfg.get("name") or "qwen35-9b"),
        "adapter": adapter_name,
        "warm": warm,
        "trace_logging": traces.enabled(cfg),
        "traces": int(tsum.get("total_traces", 0)),
        "feedback": int(tsum.get("total_feedback", 0)),
    }


def _saved_drafts(events):
    out = {}
    for jid, ev in events.items():
        raw = ev.get("draft")
        if not raw:
            continue
        try:
            out[jid] = json.loads(raw)
        except ValueError:
            pass
    return out


def state():
    cfg = jobs.settings()["search"]
    shortlisted = jobs.shortlist(jobs.snapshot(), cfg)
    events = tracking.current(jobs.DB)
    rows = tracking.available(shortlisted, events)
    profile = candidate.contact(DATA)
    groups = bank().groups()
    return dict(profile=profile, resume="\n".join("- " + s for s in candidate.experience(DATA)),
                search=cfg, jobs=[jobs.summary(j) for j in rows], groups=groups,
                drafts=_saved_drafts(events),
                applications=applications(groups=groups, reopenable={j["id"] for j in shortlisted}),
                fill=FILL.status(), resume_file=candidate.resume_file_info(DATA),
                chrome_profile=chrome_profile_info(), runtime=runtime_status())


def bank():
    return questions.Bank(DATA / "answers.sqlite3")


def _profile_for_model():
    path = DATA / "profile.json"
    if path.exists():
        try:
            return json.loads(path.read_text())
        except ValueError:
            pass
    return candidate.contact(DATA)


def _saved_qa_for_model(groups):
    return [
        {
            "label": g["forms"][0]["label"],
            "answer": ", ".join(g["answer"]) if isinstance(g["answer"], list) else str(g["answer"]),
        }
        for g in groups
        if g.get("answer") is not None and g.get("forms")
    ]


def _jobs_for_groups(groups, ids=None):
    found = {}
    for g in groups:
        if g.get("answer") is not None:
            continue
        for f in g.get("forms", ()):
            jid = f.get("job_id")
            if not jid or jid in found or (ids is not None and jid not in ids):
                continue
            try:
                found[jid] = jobs.lookup(jid, active=False)
            except KeyError:
                pass
    return found


def _log_answer_feedback(cfg, gid, label, source, proposed, final):
    if source not in {"qwen", "match"}:
        return
    edited = proposed is not None and final != proposed
    try:
        traces.log_feedback(
            cfg=cfg, data=DATA, task="auto_answer",
            outcome="edited" if edited else "accepted",
            payload={
                "id": gid,
                "label": str(label or "")[:300],
                "source": source,
                "edited": edited,
                "proposed_len": len(json.dumps(proposed, ensure_ascii=False)) if proposed is not None else 0,
                "final_len": len(json.dumps(final, ensure_ascii=False)) if final is not None else 0,
            },
        )
    except Exception:
        pass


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
    for item in (*report.get("issues", ()), *report.get("optional_fields", ())):
        low = item["field"].lower()
        group = by_label.get(low)
        if group:
            item["group_id"] = group["id"]
            if not item.get("options") and group.get("options"):
                item["options"] = list(group["options"])
            if not item.get("value") and isinstance(group.get("answer"), (str, list)):
                item["suggested"] = group["answer"]
        ckey = item.get("contact_key")
        if ckey and not item.get("value") and profile.get(ckey):
            item["suggested"] = profile[ckey]
        if item.get("kind") == "file":
            item["resume_file"] = rinfo
    return report


def _save_resolved_answer(job_id, label, kind, value, contact_key=None, options=(), description="", required=False, multi=False):
    if contact_key in {"first_name", "last_name", "email", "phone", "city", "country"}:
        with LOCK:
            path = DATA / "profile.json"
            saved = json.loads(path.read_text()) if path.exists() else {}
            saved[contact_key] = value
            write(path, json.dumps(saved, indent=2) + "\n")
        return "profile"
    if browser.DEMOGRAPHIC_LABEL.search(label) or browser.CONSENT_LABEL.search(label):
        return ""
    is_multi = bool((multi or kind == "checkbox") and options and isinstance(value, list))
    with LOCK:
        b = bank()
        existing = next(
            (g["id"] for g in b.groups({job_id})
             if any(f["label"].lower() == label.lower() for f in g.get("forms", ()))),
            None,
        )
        if existing is not None:
            q_kind = "multi" if is_multi else None
            b.save(existing, value, kind=q_kind, options=options if q_kind == "multi" else None)
            return "answers"
        job = jobs.lookup(job_id, active=False)
        q_kind = "multi" if is_multi else ("choice" if (kind in {"radio", "select"} or options) else "text")
        q = questions.question(job, label, options=options, required=required, kind=q_kind, description=description)
        if not q:
            return ""
        gid = b.add(job, q)
        b.save(gid, value)
        return "answers"
    return ""


def _resolve_one_issue(job_id, item):
    label = str(item.get("field", "")).strip()
    if not label:
        raise ValueError("Missing field label")
    kind = str(item.get("kind", "text")).strip() or "text"
    multi = bool(item.get("multi"))
    raw_val = item.get("value", "")
    options = item.get("options") or []
    if not isinstance(options, list) or not all(isinstance(x, str) for x in options):
        raise ValueError("Invalid options")
    if (kind == "checkbox" or multi) and options and isinstance(raw_val, list):
        val = [str(x).strip() for x in raw_val if str(x).strip()]
        if not val:
            raise ValueError("Select at least one option first.")
    else:
        val = str(raw_val).strip()
    save = bool(item.get("save", True))
    ckey = item.get("contact_key") or browser.contact_key_for_label(label)
    if kind not in {"checkbox", "file"} and not val:
        raise ValueError("Enter or choose an answer first.")
    resume_path = candidate.resume_file(DATA) if kind == "file" else None
    saved_where = ""
    if save and kind not in {"file", "combobox"} and (kind != "checkbox" or bool(options)):
        saved_where = _save_resolved_answer(
            job_id, label, kind, val, contact_key=ckey, options=options,
            description=str(item.get("description", "")), required=bool(item.get("required", False)), multi=multi,
        )
    completed, _ = FILL.resolve_field(label, kind, val, contact_key=ckey, resume_path=resume_path)
    if save and kind == "combobox":
        saved_where = _save_resolved_answer(
            job_id, label, kind, val, contact_key=ckey, options=options,
            description=str(item.get("description", "")), required=bool(item.get("required", False)), multi=multi,
        )
    return completed, saved_where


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
        gid = int(body["id"])
        db.save(gid, body["answer"])
        _log_answer_feedback(
            jobs.settings()["model"], gid, body.get("label"),
            body.get("source"), body.get("proposed_answer"), body["answer"],
        )
        groups = db.groups()
        shortlisted = jobs.shortlist(jobs.snapshot(), jobs.settings()["search"])
        return dict(groups=groups, applications=applications(
            groups=groups, reopenable={j["id"] for j in shortlisted}), runtime=runtime_status())
    if action == "match_questions":
        ids = set(body["ids"]) if body.get("ids") else None
        matches = questions.suggest_matches(
            bank().groups(), cfg=jobs.settings()["model"], job_ids=ids, data=DATA
        )
        return dict(matches=matches, runtime=runtime_status())
    if action == "auto_answer":
        ids = set(body["ids"]) if body.get("ids") else None
        groups = bank().groups()
        res = questions.auto_answer(
            groups,
            profile=_profile_for_model(),
            resume_bullets=candidate.experience(DATA),
            jobs_by_id=_jobs_for_groups(groups, ids),
            cfg=jobs.settings()["model"],
            job_ids=ids,
            data=DATA,
        )
        return dict(matches=res["matches"], drafted=res["drafted"], runtime=runtime_status())
    if action == "answer_batch":
        items = body.get("items")
        if not isinstance(items, list) or not items:
            raise ValueError("Provide at least one answer to save.")
        db = bank()
        cfg_model = jobs.settings()["model"]
        saved_count = 0
        merged_count = 0
        for item in items:
            if not isinstance(item, dict) or "id" not in item:
                continue
            gid = int(item["id"])
            ans = item.get("answer")
            source = item.get("source")
            proposed = item.get("proposed_answer")
            merge_target = item.get("merge_target")
            edited = proposed is not None and ans != proposed
            if merge_target is not None and not edited:
                try:
                    db.merge(gid, int(merge_target))
                    merged_count += 1
                    _log_answer_feedback(cfg_model, gid, item.get("label"), "match", proposed, ans)
                    continue
                except ValueError:
                    pass
            db.save(gid, ans)
            saved_count += 1
            _log_answer_feedback(cfg_model, gid, item.get("label"), source, proposed, ans)
        groups = db.groups()
        shortlisted = jobs.shortlist(jobs.snapshot(), jobs.settings()["search"])
        return dict(
            saved=saved_count,
            merged=merged_count,
            groups=groups,
            applications=applications(groups=groups, reopenable={j["id"] for j in shortlisted}),
            runtime=runtime_status(),
        )
    if action == "prepare_fill":
        job_id = str(body.get("id", "")).strip()
        if not job_id:
            raise ValueError("Missing job id")
        job = jobs.lookup(job_id)
        db = bank()
        cfg_model = jobs.settings()["model"]
        scan_error = ""
        for scanned_job, prompts, err in questions.scan([job]):
            if err:
                scan_error = str(err)[:300]
            else:
                db.remember(scanned_job, prompts)
        groups_before = db.groups()
        auto_answered = []
        matched_count = 0
        drafted_count = 0
        has_missing = any(
            g.get("answer") is None and any(f["job_id"] == job_id for f in g["forms"])
            for g in groups_before
        )
        if has_missing:
            res = questions.auto_answer(
                groups_before,
                profile=_profile_for_model(),
                resume_bullets=candidate.experience(DATA),
                jobs_by_id={job_id: job},
                cfg=cfg_model,
                job_ids={job_id},
                data=DATA,
            )
            by_id = {g["id"]: g for g in groups_before}
            for m in res["matches"]:
                uid = m["unanswered_id"]
                label = by_id[uid]["forms"][0]["label"] if uid in by_id else m["known_label"]
                if m.get("can_merge"):
                    try:
                        db.merge(uid, m["known_id"])
                    except ValueError:
                        db.save(uid, m["answer"])
                else:
                    db.save(uid, m["answer"])
                matched_count += 1
                auto_answered.append({
                    "id": uid, "label": label, "answer": m["answer"],
                    "source": "match", "reason": m["reason"],
                })
            for d in res["drafted"]:
                try:
                    db.save(d["id"], d["answer"])
                except ValueError:
                    continue
                drafted_count += 1
                auto_answered.append({
                    "id": d["id"], "label": d["label"], "answer": d["answer"],
                    "source": "qwen", "reason": d["reason"],
                })
        values, job_groups, resume_path = fill_inputs(job_id)
        fill_state = FILL.open(job, values, job_groups, resume_path=resume_path)
        completed = []
        agent_actions = []
        report = None
        if fill_state.get("verified"):
            fill_state = FILL.preview(values, job_groups, resume_path=resume_path)
            prev = fill_state.get("preview")
            if prev and (prev.get("contacts") or prev.get("answers") or prev.get("actions") or prev.get("resume")):
                completed, fill_state = FILL.apply(
                    prev["token"],
                    contacts=[c["key"] for c in prev.get("contacts", ())],
                    answers=[a["label"] for a in prev.get("answers", ())],
                    actions=[a["key"] for a in prev.get("actions", ())],
                    resume=bool(prev.get("resume")),
                )
            agent_actions, fill_state = FILL.agent_fill(
                profile=_profile_for_model(),
                resume_bullets=candidate.experience(DATA),
                saved_answers=_saved_qa_for_model(db.groups()),
                cfg=cfg_model,
                data=DATA,
                resume_path=resume_path,
            )
            if agent_actions:
                completed = list(completed) + [a["field"] for a in agent_actions if a["field"] not in completed]
            report, fill_state = FILL.audit(cfg=cfg_model, data=DATA)
            _enrich_verification(report, job_id)
        all_groups = db.groups()
        remaining = sum(
            1 for g in all_groups
            if g.get("answer") is None and any(f["job_id"] == job_id for f in g["forms"])
        )
        shortlisted = jobs.shortlist(jobs.snapshot(), jobs.settings()["search"])
        return dict(
            job_id=job_id,
            scan_error=scan_error,
            auto_answered=auto_answered,
            agent_actions=agent_actions,
            matched_count=matched_count,
            drafted_count=drafted_count,
            remaining_unanswered=remaining,
            filled=completed,
            verification=report,
            fill=fill_state,
            groups=all_groups,
            applications=applications(groups=all_groups, reopenable={j["id"] for j in shortlisted}),
            chrome_profile=chrome_profile_info(),
            runtime=runtime_status(),
        )
    if action == "model_unload":
        stopped = inference.unload_server(data=DATA)
        return dict(unloaded=bool(stopped), runtime=runtime_status())
    if action == "draft":
        job_id = str(body.get("id", "")).strip()
        if not job_id:
            raise ValueError("Missing job id")
        bullets = candidate.experience(DATA)
        if not bullets:
            raise ValueError("Add at least one experience bullet (30–500 chars) under Profile before drafting.")
        resume_text = "\n".join("- " + text for text in bullets)
        job = jobs.lookup(job_id, active=False)
        payload = dict(
            title=job["title"],
            company=job["company"],
            description=job["description"][:10000],
            resume=resume_text,
        )
        draft_obj = dict(inference.draft_job(payload, cfg=jobs.settings()["model"], data=DATA))
        draft_obj["model_draft"] = draft_obj.get("draft", "")
        cur_stage = tracking.current(jobs.DB).get(job_id, {}).get("stage")
        if cur_stage not in tracking.LOCKED:
            tracking.record(jobs.DB, job, "drafted", draft=draft_obj)
        return dict(job_id=job_id, draft=draft_obj, runtime=runtime_status())
    if action == "draft_save":
        job_id = str(body.get("id", "")).strip()
        text = str(body.get("draft", "")).strip()
        if not job_id or not text:
            raise ValueError("Enter draft text before saving.")
        if len(text) > 12000:
            raise ValueError("Draft must be 12,000 characters or fewer.")
        job = jobs.lookup(job_id, active=False)
        events = tracking.current(jobs.DB)
        prev = {}
        if events.get(job_id, {}).get("draft"):
            try:
                prev = json.loads(events[job_id]["draft"])
            except ValueError:
                prev = {}
        model_draft = str(body.get("model_draft") or prev.get("model_draft") or prev.get("draft") or "")
        saved_draft = {
            "evidence": prev.get("evidence") or [],
            "assessment": str(body.get("assessment") if body.get("assessment") is not None else prev.get("assessment", "")).strip(),
            "draft": text,
            "model_draft": model_draft,
            "edited": bool(model_draft and text != model_draft.strip()),
        }
        if events.get(job_id, {}).get("stage") not in tracking.LOCKED:
            tracking.record(jobs.DB, job, "drafted", draft=saved_draft)
        try:
            traces.log_feedback(
                cfg=jobs.settings()["model"], data=DATA, task="draft",
                outcome="edited" if saved_draft["edited"] else "accepted",
                payload={
                    "job_id": job_id,
                    "company": job.get("company", ""),
                    "title": job.get("title", ""),
                    "assessment": saved_draft["assessment"],
                    "model_draft": model_draft,
                    "edited_draft": text,
                },
            )
        except Exception:
            pass
        return dict(job_id=job_id, draft=saved_draft, runtime=runtime_status())
    if action == "merge_question":
        db = bank()
        source_id, target_id = int(body["source"]), int(body["target"])
        before = {g["id"]: g["forms"][0] for g in db.groups() if g.get("forms")}
        db.merge(source_id, target_id)
        try:
            src_q, dst_q = before.get(source_id), before.get(target_id)
            if src_q and dst_q:
                traces.log_feedback(
                    cfg=jobs.settings()["model"], data=DATA, task="match_questions", outcome="merged",
                    payload={
                        "source_id": source_id, "target_id": target_id,
                        "source_label": src_q["label"], "source_description": src_q.get("description", "")[:300],
                        "target_label": dst_q["label"], "target_description": dst_q.get("description", "")[:300],
                    },
                )
        except Exception:
            pass
        groups = db.groups()
        shortlisted = jobs.shortlist(jobs.snapshot(), jobs.settings()["search"])
        return dict(groups=groups, applications=applications(
            groups=groups, reopenable={j["id"] for j in shortlisted}))
    if action == "delete_question":
        db = bank()
        db.delete(int(body["id"]))
        groups = db.groups()
        shortlisted = jobs.shortlist(jobs.snapshot(), jobs.settings()["search"])
        return dict(groups=groups, applications=applications(
            groups=groups, reopenable={j["id"] for j in shortlisted}))
    if action == "remove_scanned_job":
        job_id = str(body.get("job_id", "")).strip()
        if not job_id:
            raise ValueError("Missing job id")
        db = bank()
        removed = db.remove_job(job_id)
        groups = db.groups()
        shortlisted = jobs.shortlist(jobs.snapshot(), jobs.settings()["search"])
        return dict(removed=removed, groups=groups, applications=applications(
            groups=groups, reopenable={j["id"] for j in shortlisted}))
    if action == "prune_inactive_questions":
        db = bank()
        shortlisted = jobs.shortlist(jobs.snapshot(), jobs.settings()["search"])
        active_ids = {j["id"] for j in tracking.available(shortlisted, tracking.current(jobs.DB))}
        removed = db.prune_unanswered(active_ids)
        groups = db.groups()
        return dict(removed=removed, groups=groups, applications=applications(
            groups=groups, reopenable={j["id"] for j in shortlisted}))
    if action == "track":
        job_id = str(body["id"])
        stage = body["stage"]
        if stage == "saved" and job_id.startswith("manual/"):
            raise ValueError("Manual applications cannot be moved to Matches")
        listing = jobs.lookup(job_id, active=False)
        note = str(body.get("note", "")).strip()
        tracking.record(jobs.DB, listing, stage, note)
        try:
            traces.log_feedback(
                cfg=jobs.settings()["model"], data=DATA, task="track", outcome=stage,
                payload={"job_id": job_id, "company": listing.get("company", ""),
                         "title": listing.get("title", ""), "location": listing.get("location", ""),
                         "pay": listing.get("pay", ""), "note": note},
            )
        except Exception:
            pass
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
    if action == "fill_combobox_options":
        field = str(body.get("field", "")).strip()
        if not field:
            raise ValueError("Missing field label")
        query = str(body.get("query", "")).strip()[:120]
        return dict(field=field, options=FILL.search_combobox(field, query))
    if action == "fill_agent":
        current = FILL.status()
        if not current.get("active"):
            raise ValueError("Chrome window is closed. Click Fill in Chrome to open it again.")
        cfg_model = jobs.settings()["model"]
        actions_done, fill_state = FILL.agent_fill(
            profile=_profile_for_model(),
            resume_bullets=candidate.experience(DATA),
            saved_answers=_saved_qa_for_model(bank().groups()),
            cfg=cfg_model,
            data=DATA,
            resume_path=candidate.resume_file(DATA),
        )
        report, fill_state = FILL.audit(cfg=cfg_model, data=DATA)
        _enrich_verification(report, fill_state.get("job_id"))
        return dict(agent_actions=actions_done, verification=report, fill=fill_state, runtime=runtime_status())
    if action == "fill_verify":
        report, status = FILL.audit(cfg=jobs.settings()["model"], data=DATA)
        _enrich_verification(report, status.get("job_id"))
        return dict(verification=report, fill=status, runtime=runtime_status())
    if action == "fill_dismiss":
        current = FILL.status()
        if not current.get("active"):
            raise ValueError("Chrome window is closed. Click Fill in Chrome to open it again.")
        field = str(body.get("field", "")).strip()
        if not field:
            raise ValueError("Missing field label")
        report, status = FILL.dismiss_issue(field, source=str(body.get("source", "qwen")))
        _enrich_verification(report, status.get("job_id"))
        try:
            traces.log_feedback(
                cfg=jobs.settings()["model"], data=DATA, task="verify_form", outcome="dismissed",
                payload={
                    "job_id": current["job_id"],
                    "field": field,
                    "severity": str(body.get("severity", "")),
                    "message": str(body.get("message", ""))[:500],
                },
            )
        except Exception:
            pass
        return dict(verification=report, fill=status, runtime=runtime_status())
    if action == "fill_resolve":
        current = FILL.status()
        if not current.get("active"):
            raise ValueError("Chrome window is closed. Click Fill in Chrome to open it again.")
        job_id = current["job_id"]
        completed, saved_where = _resolve_one_issue(job_id, body)
        report, status = FILL.audit(cfg=jobs.settings()["model"], data=DATA)
        _enrich_verification(report, status.get("job_id"))
        try:
            traces.log_feedback(
                cfg=jobs.settings()["model"], data=DATA, task="verify_form", outcome="resolved",
                payload={"job_id": job_id, "field": completed, "kind": str(body.get("kind", "text")), "saved": saved_where},
            )
        except Exception:
            pass
        return dict(
            resolved=completed, saved=saved_where, verification=report, fill=status,
            profile=candidate.contact(DATA), groups=bank().groups(), runtime=runtime_status(),
        )
    if action == "fill_resolve_batch":
        current = FILL.status()
        if not current.get("active"):
            raise ValueError("Chrome window is closed. Click Fill in Chrome to open it again.")
        items = body.get("items")
        if not isinstance(items, list) or not items:
            raise ValueError("Fill in at least one answer first.")
        job_id = current["job_id"]
        resolved, errors, saved_count = [], [], 0
        for item in items[:40]:
            if not isinstance(item, dict):
                continue
            label = str(item.get("field", "")).strip() or "Field"
            try:
                completed, saved_where = _resolve_one_issue(job_id, item)
                resolved.append(completed)
                if saved_where:
                    saved_count += 1
                try:
                    traces.log_feedback(
                        cfg=jobs.settings()["model"], data=DATA, task="verify_form", outcome="resolved",
                        payload={"job_id": job_id, "field": completed, "kind": str(item.get("kind", "text")), "saved": saved_where},
                    )
                except Exception:
                    pass
            except Exception as err:
                errors.append(f"{label}: {err}")
        if not resolved:
            raise ValueError(errors[0] if errors else "No fields could be filled.")
        report, status = FILL.audit(cfg=jobs.settings()["model"], data=DATA)
        _enrich_verification(report, status.get("job_id"))
        return dict(
            resolved=resolved, saved_count=saved_count, errors=errors,
            verification=report, fill=status,
            profile=candidate.contact(DATA), groups=bank().groups(), runtime=runtime_status(),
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

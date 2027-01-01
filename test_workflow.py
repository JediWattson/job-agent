import base64
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import browser
import candidate
import jobs
import tracking
import workspace

JOB = {"id":"greenhouse/example/123", "company":"Example", "title":"Test"}


class WorkflowTests(unittest.TestCase):
    def test_contact_excludes_declarations(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            profile, bullets = candidate.extract(
                "Sample Person\nsample@example.org\n• Built reporting tools for a small product team.")
            profile["needs_sponsorship"] = False
            (folder / "profile.json").write_text(json.dumps(profile))
            self.assertEqual(set(candidate.contact(folder)), {"first_name","last_name","full_name","email"})
            self.assertEqual(len(bullets), 1)

    def test_refresh_and_transitions_preserve_history(self):
        with TemporaryDirectory() as directory:
            db = Path(directory) / "snapshot.sqlite3"
            jobs.save([JOB], db)
            tracking.record(db, JOB, "drafted", draft={"draft":"Example"})
            tracking.record(db, JOB, "applied", "Confirmed manually")
            jobs.save([], db)
            self.assertEqual(len(tracking.history(db, JOB["id"])), 2)
            self.assertEqual(tracking.available([JOB], tracking.current(db)), [])
            with self.assertRaises(ValueError):
                tracking.record(db, JOB, "drafted", draft={"draft":"replacement"})
            self.assertEqual(json.loads(tracking.current(db)[JOB["id"]]["draft"])["draft"], "Example")

    def test_exact_destination(self):
        address = "https://job-boards.greenhouse.io/example/jobs/123"
        embed = "https://job-boards.greenhouse.io/embed/job_app?for=example&token=123"
        self.assertTrue(browser.verified(address, JOB["id"]))
        self.assertTrue(browser.verified(embed, JOB["id"]))
        for bad in (address + "4", address.replace(".io", ".io.example.com"),
                    address.replace("https:", "http:"), address.replace("example", "other"),
                    embed + "4", embed.replace("for=example", "for=other"),
                    embed.replace("https:", "http:")):
            self.assertFalse(browser.verified(bad, JOB["id"]))
        branded = dict(JOB, id="greenhouse/coinbase/8173991",
                       url="https://www.coinbase.com/careers/positions/8173991?gh_jid=8173991")
        self.assertEqual(
            browser.application_url(branded),
            "https://job-boards.greenhouse.io/embed/job_app?for=coinbase&token=8173991",
        )
        self.assertEqual(browser.application_url(dict(JOB, url=address)), address)


class WorkspaceApplicationTests(unittest.TestCase):
    def test_completed_applications_preserve_snapshot_answers_and_notes(self):
        complete = dict(JOB, location="United States", pay="$150,000 – $180,000",
                        description="Build reliable developer tools.",
                        url="https://job-boards.greenhouse.io/example/jobs/123")
        other = dict(complete, id="greenhouse/example/456")
        saved = dict(complete, id="greenhouse/example/567")
        skipped = dict(complete, id="greenhouse/example/789")
        groups = [
            {"answer": "https://github.com/example", "evidence": "From résumé",
             "forms": [{"job_id": JOB["id"], "label": "GitHub URL"}]},
            {"answer": ["Python", "SQL"],
             "forms": [{"job_id": JOB["id"], "label": "Languages"}]},
            {"answer": None,
             "forms": [{"job_id": JOB["id"], "label": "Unanswered prompt"}]},
        ]
        with TemporaryDirectory() as directory:
            db = Path(directory) / "jobs.sqlite3"
            self.assertEqual(workspace.applications(db), [])
            tracking.record(db, complete, "drafted", draft={"assessment": "Check SQL", "draft": "Dear team"})
            tracking.record(db, complete, "applied", "Referred by Sam")
            tracking.record(db, other, "applied")
            tracking.record(db, complete, "interview", "")
            tracking.record(db, saved, "saved")
            tracking.record(db, skipped, "skipped")
            result = workspace.applications(db, groups=groups, reopenable={JOB["id"]})
            self.assertEqual([item["job_id"] for item in result], [JOB["id"], other["id"]])
            first = result[0]
            self.assertEqual(first["stage"], "interview")
            self.assertEqual(first["note"], "Referred by Sam")
            self.assertEqual(first["applied_at"], first["history"][1]["at"])
            self.assertEqual(first["pay"], "$150,000 – $180,000")
            self.assertEqual(first["description"], "Build reliable developer tools.")
            self.assertEqual(first["draft"], {"assessment": "Check SQL", "draft": "Dear team"})
            self.assertEqual([a["answer"] for a in first["answers"]],
                             ["https://github.com/example", "Python, SQL"])
            self.assertTrue(first["reopenable"])
            self.assertFalse(result[1]["reopenable"])
            self.assertEqual([event["stage"] for event in first["history"]],
                             ["interview", "applied", "drafted"])

    def test_track_endpoint_persists_completed_application(self):
        complete = dict(JOB, location="United States", url="https://job-boards.greenhouse.io/example/jobs/123")
        with TemporaryDirectory() as directory:
            db = Path(directory) / "jobs.sqlite3"
            with patch.object(workspace, "DATA", Path(directory)), \
                    patch.object(workspace.jobs, "DB", db), \
                    patch.object(workspace.jobs, "snapshot", return_value=[complete]), \
                    patch.object(workspace, "state", side_effect=lambda: {"applications": workspace.applications(db)}):
                result = workspace.api("track", {"id": JOB["id"], "stage": "applied", "note": "Submitted manually"})
            self.assertEqual(len(tracking.history(db, JOB["id"])), 1)
            self.assertEqual(result["applications"][0]["stage"], "applied")
            self.assertEqual(result["applications"][0]["history"][0]["note"], "Submitted manually")

    def test_manual_application_validates_and_blocks_reopen_to_matches(self):
        with TemporaryDirectory() as directory:
            db = Path(directory) / "jobs.sqlite3"
            with patch.object(workspace, "DATA", Path(directory)), \
                    patch.object(workspace.jobs, "DB", db), \
                    patch.object(workspace.jobs, "snapshot", return_value=[]), \
                    patch.object(workspace, "state", side_effect=lambda: {"applications": workspace.applications(db)}):
                for invalid in (
                    {"company": "", "title": "Engineer"},
                    {"company": "Acme", "title": "Engineer", "url": "javascript:alert(1)"},
                    {"company": "Acme", "title": "Engineer", "stage": "saved"},
                ):
                    with self.assertRaises(ValueError):
                        workspace.api("manual", invalid)
                created = workspace.api("manual", {
                    "company": "Acme", "title": "Staff Engineer", "location": "Remote",
                    "url": "https://example.com/jobs/9", "pay": "$180k – $210k",
                    "stage": "applied", "note": "Company portal", "description": "Distributed systems",
                })
                app = created["applications"][0]
                self.assertTrue(app["manual"])
                self.assertFalse(app["reopenable"])
                self.assertFalse(browser.verified("https://example.com/jobs/9", app["job_id"]))
                with self.assertRaises(ValueError):
                    workspace.api("track", {"id": app["job_id"], "stage": "saved"})
                updated = workspace.api("track", {"id": app["job_id"], "stage": "offer", "note": "Verbal offer"})
                self.assertEqual(updated["applications"][0]["stage"], "offer")
                self.assertEqual(updated["applications"][0]["note"], "Verbal offer")

    def test_fill_endpoints_validate_and_delegate_to_session(self):
        complete = dict(JOB, location="United States", url="https://job-boards.greenhouse.io/example/jobs/123")
        calls = []

        class FakeFill:
            def __init__(self):
                self.active = False

            def status(self):
                return {"active": True, "job_id": JOB["id"]} if self.active else {"active": False}

            def open(self, job, values, groups, resume_path=None):
                calls.append(("open", job["id"], values, len(groups), resume_path))
                self.active = True
                return self.status()

            def preview(self, values, groups, resume_path=None):
                calls.append(("preview", values, len(groups), resume_path))
                return {"active": True, "job_id": JOB["id"], "preview": {"token": "tok1", "contacts": [], "answers": [], "resume": None, "manual": []}}

            def apply(self, token, contacts=None, answers=None, actions=None, resume=False):
                calls.append(("apply", token, contacts, answers, actions, resume))
                return ["First name"], {"active": True, "job_id": JOB["id"], "preview": None, "filled": ["First name"]}

            def close(self):
                calls.append(("close",))
                self.active = False
                return {"active": False}

            def reset_profile(self):
                calls.append(("reset_profile",))
                self.active = False
                return {"active": False}

            def audit(self, cfg=None, data=None):
                calls.append(("audit",))
                report = {"summary": {"total": 2, "filled": 2, "required_missing": 0, "optional_empty": 0},
                          "issues": [], "model_checked": True, "model_note": ""}
                return report, {"active": True, "job_id": JOB["id"], "verification": report}

        fake = FakeFill()
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            db = folder / "jobs.sqlite3"
            with patch.object(workspace, "FILL", fake), \
                    patch.object(workspace, "DATA", folder), \
                    patch.object(workspace.jobs, "DB", db), \
                    patch.object(workspace.jobs, "snapshot", return_value=[complete]), \
                    patch.object(workspace, "fill_inputs", return_value=({"first_name": "Demo"}, [], folder / "r.pdf")):
                with self.assertRaises(ValueError):
                    workspace.api("fill_preview", {})
                saved = workspace.api("resume_file_save", {
                    "filename": "../../Demo_Resume.pdf",
                    "data": base64.b64encode(b"%PDF-1.4 demo").decode(),
                })
                self.assertEqual(saved["resume_file"]["name"], "Demo_Resume.pdf")
                opened = workspace.api("fill_open", {"id": JOB["id"]})
                self.assertTrue(opened["fill"]["active"])
                previewed = workspace.api("fill_preview", {})
                self.assertEqual(previewed["fill"]["preview"]["token"], "tok1")
                with self.assertRaises(ValueError):
                    workspace.api("fill_apply", {"token": "tok1", "contacts": "first_name"})
                with self.assertRaises(ValueError):
                    workspace.api("fill_apply", {"token": "tok1", "actions": "checkbox:Consent"})
                applied = workspace.api("fill_apply", {
                    "token": "tok1", "contacts": ["first_name"], "answers": [],
                    "actions": ["checkbox:Consent"], "resume": True,
                })
                self.assertEqual(applied["filled"], ["First name"])
                verified = workspace.api("fill_verify", {})
                self.assertEqual(verified["verification"]["issues"], [])
                closed = workspace.api("fill_close", {})
                self.assertFalse(closed["fill"]["active"])
                reset = workspace.api("chrome_profile_reset", {})
                self.assertFalse(reset["chrome_profile"]["exists"])
                deleted = workspace.api("resume_file_delete", {})
                self.assertIsNone(deleted["resume_file"])
        self.assertEqual([c[0] for c in calls], ["open", "preview", "apply", "audit", "close", "reset_profile"])
        self.assertEqual(calls[2][4], ["checkbox:Consent"])
        self.assertTrue(calls[2][5])

    def test_deterministic_and_qwen_form_audit(self):
        from contextlib import contextmanager
        fields = [
            {"label": "First Name", "kind": "text", "required": True, "value": "Demo", "filled": True, "options": []},
            {"label": "Email", "kind": "email", "required": True, "value": "not-an-email", "filled": True, "options": []},
            {"label": "Phone", "kind": "tel", "required": False, "value": "555-0199", "filled": True, "options": []},
            {"label": "Resume/CV", "kind": "file", "required": True, "value": "", "filled": False, "options": []},
            {"label": "Link to your Github profile", "kind": "text", "required": True,
             "value": "https://www.linkedin.com/in/demo", "filled": True, "options": []},
            {"label": "Work authorization", "kind": "radio", "required": True, "value": "Yes", "filled": True, "options": ["Yes", "No"]},
            {"label": "Why this company?", "kind": "textarea", "required": False,
             "value": ("Built acmapp.io for creators and love acmeapp workflows. " + ("Detail sentence. " * 35)).strip(),
             "filled": True, "options": []},
            {"label": "Very long essay", "kind": "textarea", "required": False,
             "value": "A" * 4500, "filled": True, "options": [], "max_length": 5000},
            {"label": "Short bio", "kind": "textarea", "required": False,
             "value": "B" * 100, "filled": True, "options": [], "max_length": 100},
            {"label": "Optional notes", "kind": "text", "required": False, "value": "", "filled": False, "options": []},
        ]
        summary, issues = browser.deterministic_audit(fields, expected_values={"Short bio": "B" * 140})
        self.assertEqual(summary, {"total": 10, "filled": 8, "required_missing": 1, "optional_empty": 1})
        flagged = {i["field"]: i["severity"] for i in issues}
        self.assertEqual(flagged["Email"], "error")
        self.assertEqual(flagged["Resume/CV"], "error")
        self.assertEqual(flagged["Link to your Github profile"], "error")
        self.assertEqual(flagged["Short bio"], "error")
        self.assertNotIn("Optional notes", flagged)

        captured = {}

        @contextmanager
        def fake_session(cfg=None, data=None):
            yield "http://127.0.0.1:18293/v1", "tok"

        def fake_request(port, method, path, token, payload=None, timeout=90):
            captured["payload"] = payload
            sent = json.loads(payload["messages"][1]["content"])["fields"]
            why_id = next(item["id"] for item in sent if item["label"] == "Why this company?")
            reply = json.dumps({"issues": [
                {"id": why_id, "severity": "warn", "message": "Possible typo: 'acmapp.io' vs 'acmeapp'."},
                {"id": 999, "severity": "error", "message": "Unknown id must be ignored"},
            ]})
            return 200, {"choices": [{"message": {"content": reply}}]}

        with patch("inference.session", fake_session), patch("inference._request", fake_request):
            qwen_issues, checked, note = browser.verify_form_semantics(fields, cfg={"port": 18293, "trace_logging": False})
        self.assertTrue(checked)
        self.assertEqual(note, "")
        sent_text = json.dumps(captured["payload"])
        self.assertNotIn("not-an-email", sent_text)
        self.assertNotIn("555-0199", sent_text)
        self.assertNotIn("Work authorization", sent_text)
        self.assertEqual(len(qwen_issues), 1)
        self.assertEqual(qwen_issues[0]["field"], "Why this company?")
        self.assertEqual(qwen_issues[0]["source"], "qwen")
        sent_fields = {item["label"]: item for item in json.loads(captured["payload"]["messages"][1]["content"])["fields"]}
        self.assertGreater(len(sent_fields["Why this company?"]["value"]), 500)
        self.assertNotIn("truncated", sent_fields["Why this company?"])
        self.assertEqual(sent_fields["Very long essay"]["max_length"], 5000)
        self.assertEqual(len(sent_fields["Very long essay"]["value"]), 4500)
        self.assertNotIn("truncated", sent_fields["Very long essay"])

        def fake_missing_brace(port, method, path, token, payload=None, timeout=90):
            return 200, {"choices": [{"message": {"content": '{"issues":[]'}}]}

        with patch("inference.session", fake_session), patch("inference._request", fake_missing_brace):
            clean_issues, clean_checked, clean_note = browser.verify_form_semantics(fields, cfg={"port": 18293, "trace_logging": False})
        self.assertEqual(clean_issues, [])
        self.assertTrue(clean_checked)
        self.assertEqual(clean_note, "")

    def test_fill_resolve_saves_profile_and_question_answers_and_re_audits(self):
        complete = dict(JOB, description="Build things", pay="", ceiling=0, date="2026-04-12")
        calls = []

        class FakeFill:
            def status(self):
                return {"active": True, "job_id": JOB["id"]}

            def resolve_field(self, label, kind, value, contact_key=None, resume_path=None):
                calls.append(("resolve", label, kind, value, contact_key))
                return label, self.status()

            def audit(self, cfg=None, data=None):
                calls.append(("audit",))
                report = {"summary": {"total": 2, "filled": 2, "required_missing": 0, "optional_empty": 0},
                          "issues": [], "model_checked": False, "model_note": ""}
                return report, dict(self.status(), verification=report)

        with TemporaryDirectory() as directory:
            folder = Path(directory)
            db = folder / "jobs.sqlite3"
            (folder / "profile.json").write_text(json.dumps({"first_name": "Demo"}))
            with patch.object(workspace, "FILL", FakeFill()), \
                    patch.object(workspace, "DATA", folder), \
                    patch.object(workspace.jobs, "DB", db), \
                    patch.object(workspace.jobs, "snapshot", return_value=[complete]):
                res_city = workspace.api("fill_resolve", {
                    "field": "Location (City)", "kind": "combobox", "value": "Austin, TX", "save": True,
                })
                self.assertEqual(res_city["saved"], "profile")
                self.assertEqual(res_city["profile"]["city"], "Austin, TX")
                self.assertEqual(json.loads((folder / "profile.json").read_text())["city"], "Austin, TX")

                res_q = workspace.api("fill_resolve", {
                    "field": "Favorite project", "kind": "textarea", "value": "Built a local workflow", "save": True,
                })
                self.assertEqual(res_q["saved"], "answers")
                self.assertTrue(any(g["answer"] == "Built a local workflow" for g in res_q["groups"]))

                with self.assertRaises(ValueError):
                    workspace.api("fill_resolve", {
                        "field": "Link to your Github profile", "kind": "text",
                        "value": "https://www.linkedin.com/in/wrong", "save": True,
                    })

                res_batch = workspace.api("fill_resolve_batch", {
                    "items": [
                        {"field": "School", "kind": "combobox", "value": "State University", "save": True},
                        {"field": "Discipline", "kind": "combobox", "value": "General Studies", "save": True},
                        {"field": "Link to your Github profile", "kind": "text",
                         "value": "https://www.linkedin.com/in/wrong", "save": True},
                    ]
                })
                self.assertEqual(res_batch["resolved"], ["School", "Discipline"])
                self.assertEqual(res_batch["saved_count"], 2)
                self.assertEqual(len(res_batch["errors"]), 1)
                self.assertTrue(any(g["answer"] == "State University" for g in res_batch["groups"]))
                self.assertTrue(any(g["answer"] == "General Studies" for g in res_batch["groups"]))
        self.assertEqual([c[0] for c in calls], ["resolve", "audit", "resolve", "audit", "resolve", "resolve", "audit"])

    def test_resume_file_storage_sanitizes_replaces_and_removes(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            self.assertIsNone(candidate.resume_file(folder))
            for bad_name, bad_data in (("evil.exe", b"mz"), ("empty.pdf", b""), ("big.pdf", b"x" * (candidate.MAX_UPLOAD + 1))):
                with self.assertRaises(ValueError):
                    candidate.save_resume_file(folder, bad_name, bad_data)
            info = candidate.save_resume_file(folder, "../..//Alex's Resume (2026)!.pdf", b"%PDF-1.4 test")
            self.assertEqual(info["name"], "Alexs Resume (2026).pdf")
            stored = candidate.resume_file(folder)
            self.assertEqual(stored.name, "Alexs Resume (2026).pdf")
            self.assertEqual(os.stat(stored).st_mode & 0o777, 0o600)
            candidate.save_resume_file(folder, "Updated.docx", b"PK\x03\x04")
            files = [p.name for p in (folder / candidate.RESUME_DIR).iterdir() if p.is_file()]
            self.assertEqual(files, ["Updated.docx"])
            self.assertTrue(candidate.remove_resume_file(folder))
            self.assertIsNone(candidate.resume_file(folder))

    def test_draft_dismiss_and_runtime_unload_endpoints(self):
        complete = dict(JOB, description="Build TypeScript and Python systems.", pay="$170k", ceiling=170000, date="2026-04-12")

        class FakeFill:
            def __init__(self):
                self.report = {
                    "summary": {"total": 2, "filled": 2, "required_missing": 0, "optional_empty": 0},
                    "issues": [
                        {"field": "Why Example?", "severity": "warn", "source": "qwen", "message": "Check wording"},
                        {"field": "Email", "severity": "error", "source": "deterministic", "message": "Required"},
                    ],
                    "model_checked": True,
                    "model_note": "",
                }

            def status(self):
                return {"active": True, "job_id": JOB["id"], "verification": self.report}

            def dismiss_issue(self, field, source="qwen"):
                if source != "qwen":
                    raise ValueError("Only Qwen review flags can be dismissed.")
                self.report = dict(
                    self.report,
                    issues=[i for i in self.report["issues"] if not (i["field"] == field and i["source"] == "qwen")],
                )
                return self.report, self.status()

        with TemporaryDirectory() as directory:
            folder = Path(directory)
            db = folder / "jobs.sqlite3"
            (folder / "resume.txt").write_text(
                "- Built distributed TypeScript and Python services handling 50k req/s.\n"
                "- Led PostgreSQL reliability improvements and incident response.\n"
            )
            fake_draft = {
                "evidence": ["Built distributed TypeScript and Python services handling 50k req/s."],
                "assessment": "Verify onsite expectations.",
                "draft": "Initial model draft for Example.",
            }
            fake_fill = FakeFill()
            with patch.object(workspace, "DATA", folder), \
                    patch.object(workspace, "FILL", fake_fill), \
                    patch.object(workspace.jobs, "DB", db), \
                    patch.object(workspace.jobs, "snapshot", return_value=[complete]), \
                    patch.object(workspace.inference, "draft_job", return_value=fake_draft), \
                    patch.object(workspace.inference, "warm_status", return_value={"port": 18293}), \
                    patch.object(workspace.inference, "unload_server", return_value=True):
                drafted = workspace.api("draft", {"id": JOB["id"]})
                self.assertEqual(drafted["draft"]["draft"], "Initial model draft for Example.")
                self.assertTrue(drafted["runtime"]["warm"])

                edited = workspace.api("draft_save", {
                    "id": JOB["id"],
                    "draft": "Edited human draft for Example.",
                    "assessment": "Verify onsite expectations.",
                    "model_draft": "Initial model draft for Example.",
                })
                self.assertTrue(edited["draft"]["edited"])
                self.assertEqual(edited["draft"]["draft"], "Edited human draft for Example.")

                dismissed = workspace.api("fill_dismiss", {
                    "field": "Why Example?", "severity": "warn", "source": "qwen", "message": "Check wording",
                })
                self.assertEqual([i["field"] for i in dismissed["verification"]["issues"]], ["Email"])

                unloaded = workspace.api("model_unload", {})
                self.assertTrue(unloaded["unloaded"])

                import traces
                self.assertEqual(traces.summary(folder)["total_feedback"], 2)

    def test_auto_answer_batch_and_prepare_fill_pipeline(self):
        complete = dict(JOB, url="https://job-boards.greenhouse.io/example/jobs/123",
                        description="Build distributed Python services at Example.")
        other = dict(JOB, id="greenhouse/other/999", company="Other", source="greenhouse/other",
                     description="Backend role at Other.")

        class FakeFill:
            def __init__(self):
                self.calls = []
                self.state = {"active": False}

            def status(self):
                return dict(self.state)

            def open(self, job, values, groups, resume_path=None):
                self.calls.append(("open", job["id"], len(groups)))
                self.state = {
                    "active": True, "verified": True, "job_id": job["id"],
                    "company": job["company"], "title": job["title"], "url": job["url"],
                }
                return dict(self.state)

            def preview(self, values, groups, resume_path=None):
                self.calls.append(("preview", len(groups)))
                self.state["preview"] = {
                    "token": "tok1",
                    "contacts": [{"key": "email", "label": "Email", "value": "a@example.org"}],
                    "answers": [{"label": g["forms"][0]["label"], "value": g["answer"]} for g in groups],
                    "actions": [],
                    "resume": None,
                }
                return dict(self.state)

            def apply(self, token, contacts=None, answers=None, actions=None, resume=False):
                self.calls.append(("apply", token, list(answers or ())))
                self.state.pop("preview", None)
                self.state["filled"] = list(contacts or ()) + list(answers or ())
                return list(self.state["filled"]), dict(self.state)

            def agent_fill(self, profile=None, resume_bullets=(), saved_answers=(), cfg=None, data=None, resume_path=None):
                self.calls.append(("agent_fill", len(saved_answers)))
                done = [{
                    "field": "Where are you currently located?",
                    "kind": "combobox",
                    "value": "Springfield, Illinois, United States",
                    "reason": "Matched live geo option",
                    "source": "qwen_agent",
                }]
                self.state["agent_actions"] = done
                return done, dict(self.state)

            def audit(self, cfg=None, data=None):
                self.calls.append(("audit",))
                report = {"issues": [], "model_checked": True, "model_note": ""}
                self.state["verification"] = report
                return report, dict(self.state)

        with TemporaryDirectory() as directory:
            folder = Path(directory)
            db = folder / "jobs.sqlite3"
            (folder / "resume.txt").write_text(
                "- Built distributed Python services handling 50k req/s.\n"
            )
            q_bank = workspace.questions.Bank(folder / "answers.sqlite3")
            q_bank.remember(other, [
                workspace.questions.question(other, "Will you require visa sponsorship?", ["Yes", "No"], True, "choice"),
            ])
            known_id = q_bank.groups()[0]["id"]
            q_bank.save(known_id, "No")

            scanned_qs = [
                workspace.questions.question(
                    complete,
                    "Will you now or in the future require sponsorship for employment visa status in the United States?",
                    ["Yes", "No"], True, "choice",
                ),
                workspace.questions.question(complete, "Why Example?"),
            ]

            def fake_auto(groups, **kwargs):
                by_label = {g["forms"][0]["label"]: g["id"] for g in groups if g["answer"] is None}
                return {
                    "matches": [{
                        "unanswered_id": by_label["Will you now or in the future require sponsorship for employment visa status in the United States?"],
                        "known_id": known_id,
                        "known_label": "Will you require visa sponsorship?",
                        "answer": "No",
                        "can_merge": True,
                        "reason": "Both ask about US visa sponsorship",
                    }],
                    "drafted": [{
                        "id": by_label["Why Example?"],
                        "label": "Why Example?",
                        "answer": "I built distributed Python services and am excited about Example.",
                        "source": "qwen",
                        "reason": "From résumé bullets",
                    }],
                }

            fake_fill = FakeFill()
            with patch.object(workspace, "DATA", folder), \
                    patch.object(workspace, "FILL", fake_fill), \
                    patch.object(workspace.jobs, "DB", db), \
                    patch.object(workspace.jobs, "snapshot", return_value=[complete]), \
                    patch.object(workspace.questions, "scan", return_value=[(complete, scanned_qs, None)]), \
                    patch.object(workspace.questions, "auto_answer", side_effect=fake_auto), \
                    patch.object(workspace.inference, "warm_status", return_value={"port": 18293}):
                res = workspace.api("prepare_fill", {"id": complete["id"]})
                self.assertEqual(res["matched_count"], 1)
                self.assertEqual(res["drafted_count"], 1)
                self.assertEqual(res["remaining_unanswered"], 0)
                self.assertEqual(len(res["auto_answered"]), 2)
                self.assertEqual(len(res["agent_actions"]), 1)
                self.assertEqual(len(res["filled"]), 4)
                self.assertEqual([c[0] for c in fake_fill.calls], ["open", "preview", "apply", "agent_fill", "audit"])

                # Standalone fill_agent endpoint also runs agent_fill + audit.
                agent_res = workspace.api("fill_agent", {})
                self.assertEqual(agent_res["agent_actions"][0]["value"], "Springfield, Illinois, United States")

                # Also verify answer_batch saves + logs edited vs accepted feedback.
                q_bank.remember(complete, [workspace.questions.question(complete, "Anything else?")])
                extra_id = [g["id"] for g in q_bank.groups() if g["forms"][0]["label"] == "Anything else?"][0]
                batch = workspace.api("answer_batch", {"items": [{
                    "id": extra_id,
                    "answer": "Human edited note",
                    "label": "Anything else?",
                    "source": "qwen",
                    "proposed_answer": "Model proposed note",
                }]})
                self.assertEqual(batch["saved"], 1)
                import traces
                self.assertEqual(traces.summary(folder)["total_feedback"], 1)

    def test_date_parsing_and_city_combobox_matching(self):
        from datetime import date
        base = date(2026, 12, 31)
        self.assertEqual(browser.parse_date_value("ASAP", today=base), base)
        self.assertEqual(browser.parse_date_value("Immediately", today=base), base)
        self.assertEqual(browser.parse_date_value("2 weeks notice", today=base), date(2027, 1, 14))
        self.assertEqual(browser.parse_date_value("two weeks", today=base), date(2027, 1, 14))
        self.assertEqual(browser.parse_date_value("2027-01-15", today=base), date(2027, 1, 15))
        self.assertEqual(browser.parse_date_value("01/15/2027", today=base), date(2027, 1, 15))
        self.assertEqual(browser.parse_date_value("Jan 15, 2027", today=base), date(2027, 1, 15))
        self.assertIsNone(browser.parse_date_value("Not sure yet", today=base))

        self.assertEqual(browser._combobox_mode("Where are you currently located?", "springfield, il"), "city")
        self.assertEqual(browser._combobox_mode("Location", "Springfield, IL"), "city")
        self.assertEqual(browser._combobox_mode("Country", "United States"), "country")
        opts = ["Springfield, Missouri, United States", "Springfield, Illinois, United States", "Springfield, Massachusetts, United States"]
        self.assertEqual(browser._match_option(opts, "springfield, il", mode="city"), 1)

    def test_plan_agent_fill_validates_live_options_dates_and_placeholders(self):
        from contextlib import contextmanager
        from datetime import date
        empty_fields = [
            {
                "label": "Where are you currently located?",
                "kind": "combobox",
                "required": True,
                "options": ["Springfield, Illinois, United States", "Springfield, Missouri, United States"],
                "_seed_queries": ["Springfield, Illinois"],
            },
            {
                "label": "When can you start a new role?",
                "kind": "date",
                "required": True,
                "options": [],
            },
            {
                "label": "What technical domain do you prefer?",
                "kind": "radio",
                "required": True,
                "options": ["Front End", "Back End", "Distributed Systems"],
            },
            {
                "label": "Referral name",
                "kind": "text",
                "required": False,
                "options": [],
            },
        ]

        @contextmanager
        def fake_session(*args, **kwargs):
            yield ("http://127.0.0.1:18293/v1", "tok")

        def fake_request(port, method, path, token, payload=None, timeout=180):
            user = json.loads(payload["messages"][1]["content"])
            out = []
            for q in user["questions"]:
                lbl = q["label"]
                if lbl == "Where are you currently located?":
                    out.append({"id": q["id"], "answer": "Springfield, Illinois, United States", "reason": "Matches Springfield, IL"})
                elif lbl == "When can you start a new role?":
                    out.append({"id": q["id"], "answer": "12/31/2026", "reason": "ASAP maps to today"})
                elif lbl == "What technical domain do you prefer?":
                    out.append({"id": q["id"], "answer": "Quantum Computing", "reason": "Invalid"})
                elif lbl == "Referral name":
                    out.append({"id": q["id"], "answer": "[Insert Name]", "reason": "Placeholder"})
            return 200, {"choices": [{"message": {"content": json.dumps({"answers": out})}}]}

        with patch("inference.session", fake_session), patch("inference._request", fake_request):
            decisions = browser.plan_agent_fill(
                empty_fields,
                job=JOB,
                profile={"city": "Springfield, IL", "country": "United States"},
                resume_bullets=["Built distributed Python systems."],
                saved_answers=[{"label": "When can you start a new role?", "answer": "ASAP"}],
                cfg={"port": 18293, "trace_logging": False},
                today=date(2026, 12, 31),
            )

        with TemporaryDirectory() as directory:
            resume_file = Path(directory) / "resume.pdf"
            resume_file.write_bytes(b"%PDF-1.4\n")
            file_fields = [
                {"label": "Autofill from resume", "description": "Upload your resume here to autofill key application fields",
                 "kind": "file", "required": False, "options": ["Attach resume", "Skip"], "_file_index": 0},
                {"label": "Resume", "description": "Resume Upload File or drag and drop here",
                 "kind": "file", "required": True, "options": ["Attach resume", "Skip"], "_file_index": 1},
                {"label": "Cover Letter", "description": "Optional cover letter",
                 "kind": "file", "required": False, "options": ["Attach resume", "Skip"], "_file_index": 2},
            ]

            def fake_file_request(port, method, path, token, payload=None, timeout=180):
                user = json.loads(payload["messages"][1]["content"])
                self.assertEqual(user["profile"].get("resume_file"), "resume.pdf")
                out = [
                    {"id": q["id"], "answer": "Attach resume" if q["label"] == "Resume" else "Skip", "reason": "main upload"}
                    for q in user["questions"]
                ]
                return 200, {"choices": [{"message": {"content": json.dumps({"answers": out})}}]}

            with patch("inference.session", fake_session), patch("inference._request", fake_file_request):
                file_decisions = browser.plan_agent_fill(
                    file_fields,
                    job=JOB,
                    profile={"city": "Springfield, IL"},
                    cfg={"port": 18293, "trace_logging": False},
                    resume_path=resume_file,
                )
            self.assertEqual(len(file_decisions), 1)
            self.assertEqual(file_decisions[0]["field"], "Resume")
            self.assertEqual(file_decisions[0]["file_index"], 1)
            self.assertEqual(file_decisions[0]["value"], "resume.pdf")

        self.assertEqual([d["field"] for d in decisions], [
            "Where are you currently located?",
            "When can you start a new role?",
        ])
        self.assertEqual(decisions[0]["seed_queries"], ["Springfield, Illinois"])

    def test_resume_plan_ignores_autofill_uploader_and_cover_letter(self):
        with TemporaryDirectory() as directory:
            resume_file = Path(directory) / "resume.pdf"
            resume_file.write_bytes(b"%PDF-1.4\n")

            class FakeLocator:
                def nth(self, idx):
                    return ("file_input", idx)

            class FakePage:
                def evaluate(self, _script):
                    return [
                        {"index": 0, "own": "", "box": "Autofill from resume", "display": "Autofill from resume"},
                        {"index": 1, "own": "Resume _systemfield_resume", "box": "Resume", "display": "Resume"},
                        {"index": 2, "own": "Cover Letter", "box": "Cover Letter", "display": "Cover Letter"},
                    ]

                def locator(self, _sel):
                    return FakeLocator()

            found = browser.resume_plan(FakePage(), resume_file)
            self.assertIsNotNone(found)
            loc, label = found
            self.assertEqual(loc, ("file_input", 1))
            self.assertEqual(label, "Resume")

    def test_question_delete_remove_job_and_prune_endpoints(self):
        active_job = dict(JOB, title="Software Engineer", location="Remote, US",
                          description="Build things", pay="", ceiling=0, date="2026-04-12")
        applied_job = dict(active_job, id="greenhouse/example/999", company="DoneCo")
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            db = folder / "jobs.sqlite3"
            tracking.record(db, applied_job, "applied")
            with patch.object(workspace, "DATA", folder), \
                    patch.object(workspace.jobs, "DB", db), \
                    patch.object(workspace.jobs, "snapshot", return_value=[active_job, applied_job]), \
                    patch.object(workspace.jobs, "settings", return_value={"search": {"roles": "engineer", "skills": "", "regions": "", "exclude": "", "remote": False, "hybrid": True, "floor": 0}}):
                b = workspace.bank()
                b.remember(active_job, [workspace.questions.question(active_job, "Why active?"),
                                        workspace.questions.question(active_job, "Delete me?")])
                b.remember(applied_job, [workspace.questions.question(applied_job, "Stale optional?")])
                pruned = workspace.api("prune_inactive_questions", {})
                self.assertEqual(pruned["removed"], 1)
                labels = {g["forms"][0]["label"] for g in pruned["groups"]}
                self.assertEqual(labels, {"Why active?", "Delete me?"})

                del_id = next(g["id"] for g in pruned["groups"] if g["forms"][0]["label"] == "Delete me?")
                after_del = workspace.api("delete_question", {"id": del_id})
                self.assertEqual([g["forms"][0]["label"] for g in after_del["groups"]], ["Why active?"])

                after_rm = workspace.api("remove_scanned_job", {"job_id": active_job["id"]})
                self.assertEqual(after_rm["removed"], 1)
                self.assertEqual(after_rm["groups"], [])


if __name__ == "__main__":
    unittest.main()

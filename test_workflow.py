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
        self.assertTrue(browser.verified(address, JOB["id"]))
        for bad in (address + "4", address.replace(".io", ".io.example.com"),
                    address.replace("https:", "http:"), address.replace("example", "other")):
            self.assertFalse(browser.verified(bad, JOB["id"]))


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
            with patch.object(workspace.jobs, "DB", db), \
                    patch.object(workspace.jobs, "snapshot", return_value=[complete]), \
                    patch.object(workspace, "state", side_effect=lambda: {"applications": workspace.applications(db)}):
                result = workspace.api("track", {"id": JOB["id"], "stage": "applied", "note": "Submitted manually"})
            self.assertEqual(len(tracking.history(db, JOB["id"])), 1)
            self.assertEqual(result["applications"][0]["stage"], "applied")
            self.assertEqual(result["applications"][0]["history"][0]["note"], "Submitted manually")

    def test_manual_application_validates_and_blocks_reopen_to_matches(self):
        with TemporaryDirectory() as directory:
            db = Path(directory) / "jobs.sqlite3"
            with patch.object(workspace.jobs, "DB", db), \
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
            qwen_issues, checked, note = browser.verify_form_semantics(fields, cfg={"port": 18293})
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
            clean_issues, clean_checked, clean_note = browser.verify_form_semantics(fields, cfg={"port": 18293})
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
        self.assertEqual([c[0] for c in calls], ["resolve", "audit", "resolve", "audit"])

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


if __name__ == "__main__":
    unittest.main()

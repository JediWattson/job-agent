from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import candidate
import questions as q

JOB = dict(id="greenhouse/example/123", company="Example", source="greenhouse/example",
           title="Engineer", location="United States")
OTHER = dict(JOB, id="greenhouse/other/345", company="Other", source="greenhouse/other")


class AnswerTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "answers.sqlite3"
        self.bank = q.Bank(self.path)

    def test_new_job_reuses_answer_after_restart_and_forgets(self):
        self.bank.remember(JOB, [q.question(JOB, "LinkedIn Profile*")])
        number = self.bank.groups()[0]["id"]
        self.bank.save(number, "https://example.org/person")
        self.bank.remember(OTHER, [q.question(OTHER, "Linkedin profile URL")])
        reopened = q.Bank(self.path)
        groups = reopened.groups()
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0]["forms"]), 2)
        self.assertEqual(reopened.groups({OTHER["id"]})[0]["answer"], "https://example.org/person")
        reopened.save(number, "new")
        self.assertEqual(self.bank.groups()[0]["answer"], "new")
        reopened.save(number, None)
        self.assertIsNone(self.bank.groups()[0]["answer"])

    def test_delete_remove_job_and_prune_unanswered_preserve_saved(self):
        self.bank.remember(JOB, [q.question(JOB, "LinkedIn Profile*"), q.question(JOB, "Why Example?")])
        self.bank.remember(OTHER, [q.question(OTHER, "Why Other?")])
        by_lbl = {g["forms"][0]["label"]: g["id"] for g in self.bank.groups()}
        self.bank.save(by_lbl["LinkedIn Profile"], "https://linkedin.com/in/demo")

        # Removing JOB drops its unanswered prompt ("Why Example?") while keeping saved "LinkedIn Profile"
        self.bank.remove_job(JOB["id"])
        labels = {g["forms"][0]["label"] for g in self.bank.groups()}
        self.assertIn("LinkedIn Profile", labels)
        self.assertNotIn("Why Example?", labels)
        self.assertIn("Why Other?", labels)

        # Pruning with no active jobs drops unanswered "Why Other?" while preserving saved "LinkedIn Profile"
        removed = self.bank.prune_unanswered(set())
        self.assertEqual(removed, 1)
        remaining = self.bank.groups()
        self.assertEqual([g["forms"][0]["label"] for g in remaining], ["LinkedIn Profile"])

        # Explicit delete removes a prompt completely
        self.bank.delete(remaining[0]["id"])
        self.assertEqual(self.bank.groups(), [])

    def test_scope(self):
        same = dict(JOB, id="greenhouse/example/456")
        label = "Will you require visa sponsorship?"
        original = q.question(JOB, label)["key"]
        self.assertEqual(original, q.question(same, label)["key"])
        for other in [OTHER, dict(same,location="Canada")]:
            self.assertNotEqual(original, q.question(other, label)["key"])
        self.assertNotEqual(original, q.question(JOB, "Will you require visa sponsorship in future?")["key"])
        for label in ("Why this role?", "What is your salary expectation?", "Why us?"):
            self.assertNotEqual(q.question(JOB, label)["key"], q.question(same, label)["key"])
        usa = q.question(JOB, "Are you currently authorized to work in the U.S.?")
        self.assertEqual(usa["key"], q.question(OTHER, "Are you legally authorized to work in the United States?")["key"])
        self.assertNotEqual(usa["key"], q.question(OTHER, "Are you authorized to work in Canada?")["key"])

    def test_new_options_require_new_answer(self):
        a = q.question(JOB, "Programming language", ["Python","Go"], True, "choice")
        b = q.question(JOB, "Programming language", ["Go","Python"], True, "choice")
        self.assertEqual(a["key"], b["key"])
        self.bank.remember(JOB,[a])
        number = self.bank.groups()[0]["id"]
        with self.assertRaises(ValueError):
            self.bank.save(number, "Kotlin")
        self.bank.save(number, "Python")
        c = q.question(JOB, "Programming language", ["Go","Java"], True, "choice")
        self.bank.remember(JOB,[c])
        self.assertIsNone(self.bank.groups({JOB["id"]})[0]["answer"])

    @patch("questions.requests.get")
    def test_only_custom_greenhouse_questions(self, get):
        fields = [{"type":"input_text","values":[]}]
        get.return_value.json.return_value = dict(id=123, questions=[
            dict(label=label, fields=fields) for label in
            ("First Name","Email","I consent to calls","What is your gender?","GitHub URL")])
        result = q.greenhouse(JOB)
        self.assertEqual([item["label"] for item in result], ["GitHub URL"])
        self.assertEqual(get.call_args.kwargs["params"], {"questions":"true"})

    def test_untrusted_upload(self):
        with self.assertRaises(ValueError):
            candidate.parse_upload("file.docx", b"broken")
        with self.assertRaises(ValueError):
            candidate.parse_upload("file.exe", b"broken")
        data = candidate.parse_upload("resume.txt", b"Test Person\na@example.org\n- Built inventory management tools with Python.")
        self.assertNotIn("@", data["resume"])

    def test_expanded_aliases_and_legacy_sqlite_reconcile(self):
        self.assertEqual(
            q.question(JOB, "LinkedIn Profile URL")["key"],
            q.question(OTHER, "Link to your LinkedIn profile")["key"],
        )
        self.assertEqual(
            q.question(JOB, "GitHub")["key"],
            q.question(OTHER, "Link to your Github profile")["key"],
        )
        self.assertNotEqual(
            q.question(JOB, "GitHub")["key"],
            q.question(OTHER, "GitHub", description="Please provide your GitHub username.")["key"],
        )
        self.assertEqual(
            q.question(JOB, "What country are you based in?")["key"],
            q.question(OTHER, "Location", description="Country you're currently residing in")["key"],
        )

        # Simulate pre-existing split rows in SQLite before the alias expansion,
        # with the legacy exact-key row having a lower ID than the canonical row.
        legacy = dict(
            key='["all", ["exact", "link to your linkedin profile"], "text", []]',
            label="Link to your LinkedIn profile", description="", alias=None,
            options=[], required=False, kind="text", scope="all",
            location="United States", job_id=OTHER["id"], company="Other", title="Engineer",
        )
        canonical = q.question(JOB, "LinkedIn Profile URL")
        with sqlite3.connect(self.path) as db:
            db.execute("INSERT INTO prompts(id,identity,question,answer) VALUES (1,?,?,NULL)",
                       (legacy["key"], json.dumps(legacy)))
            db.execute("INSERT INTO forms(job,prompt,data) VALUES (?,1,?)",
                       (OTHER["id"], json.dumps(legacy)))
            db.execute("INSERT INTO prompts(id,identity,question,answer) VALUES (2,?,?,?)",
                       (canonical["key"], json.dumps(canonical), "https://linkedin.com/in/example"))
            db.execute("INSERT INTO forms(job,prompt,data) VALUES (?,2,?)",
                       (JOB["id"], json.dumps(canonical)))

        reconciled = q.Bank(self.path)
        groups = reconciled.groups()
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["answer"], "https://linkedin.com/in/example")
        self.assertEqual(len(groups[0]["forms"]), 2)
        self.assertEqual(reconciled.groups({OTHER["id"]})[0]["forms"][0]["alias"], "linkedin")

    def test_merge_persists_across_rescan_and_blocks_same_form(self):
        first = q.question(JOB, "Portfolio URL")
        second = q.question(OTHER, "Share a link to work you are proud of")
        same_form = q.question(JOB, "Other Website")
        self.bank.remember(JOB, [first, same_form])
        self.bank.remember(OTHER, [second])
        by_label = {g["forms"][0]["label"]: g["id"] for g in self.bank.groups()}
        self.bank.save(by_label["Portfolio URL"], "https://example.dev")

        with self.assertRaises(ValueError):
            self.bank.merge(by_label["Other Website"], by_label["Portfolio URL"])

        self.bank.merge(by_label["Share a link to work you are proud of"], by_label["Portfolio URL"])
        self.assertEqual(self.bank.groups({OTHER["id"]})[0]["answer"], "https://example.dev")

        # Re-scanning OTHER keeps the prompt merged into Portfolio URL.
        self.bank.remember(OTHER, [second])
        self.assertEqual(self.bank.groups({OTHER["id"]})[0]["answer"], "https://example.dev")

    def test_suggest_matches_omits_private_answers_and_supports_choices(self):
        third = dict(JOB, id="greenhouse/third/999", company="Third", source="greenhouse/third")
        self.bank.remember(JOB, [
            q.question(JOB, "Portfolio URL"),
            q.question(JOB, "Other Website"),
            q.question(JOB, "Will you require visa sponsorship?", ["Yes", "No"], True, "choice"),
        ])
        self.bank.remember(OTHER, [
            q.question(OTHER, "Where can we view your personal site or blog?"),
            q.question(OTHER, "Will you now or in the future require sponsorship for employment visa status in the United States?",
                       ["Yes", "No"], True, "choice"),
        ])
        self.bank.remember(third, [
            q.question(third, "Do you need visa sponsorship?", ["No", "Yes", "Unsure"], True, "choice"),
            q.question(third, "Preferred office", ["NYC", "SF"], True, "choice"),
        ])
        by_label = {g["forms"][0]["label"]: g["id"] for g in self.bank.groups()}
        secret_answer = "https://private-portfolio-token.example.org"
        self.bank.save(by_label["Portfolio URL"], secret_answer)
        self.bank.save(by_label["Will you require visa sponsorship?"], "No")
        groups = self.bank.groups()

        captured = {}

        @contextmanager
        def fake_session(*args, **kwargs):
            yield ("http://127.0.0.1:18293/v1", "tok")

        def fake_request(port, method, path, token, payload=None, timeout=120):
            captured["payload"] = payload
            reply = json.dumps({"matches": [
                {"unanswered_id": by_label["Where can we view your personal site or blog?"],
                 "known_id": by_label["Portfolio URL"], "reason": "Both ask for personal website"},
                {"unanswered_id": by_label["Will you now or in the future require sponsorship for employment visa status in the United States?"],
                 "known_id": by_label["Will you require visa sponsorship?"], "reason": "Both ask about US visa sponsorship"},
                {"unanswered_id": by_label["Do you need visa sponsorship?"],
                 "known_id": by_label["Will you require visa sponsorship?"], "reason": "Both ask about visa sponsorship"},
                # Model tries to merge two fields from the same form (must be rejected):
                {"unanswered_id": by_label["Other Website"],
                 "known_id": by_label["Portfolio URL"], "reason": "Both websites"},
                # Model tries to fill incompatible option (must be rejected):
                {"unanswered_id": by_label["Preferred office"],
                 "known_id": by_label["Will you require visa sponsorship?"], "reason": "Bad option"},
            ]})
            return 200, {"choices": [{"message": {"content": reply}}]}

        with patch("inference.session", fake_session), patch("inference._request", fake_request):
            matches = q.suggest_matches(groups, cfg={"port": 18293, "trace_logging": False})

        sent_text = json.dumps(captured["payload"])
        self.assertNotIn(secret_answer, sent_text)
        self.assertIn("sponsorship", sent_text.lower())
        by_uid = {m["unanswered_id"]: m for m in matches}
        self.assertEqual(len(matches), 3)
        self.assertEqual(by_uid[by_label["Where can we view your personal site or blog?"]]["answer"], secret_answer)
        self.assertTrue(by_uid[by_label["Where can we view your personal site or blog?"]]["can_merge"])
        us_spon = by_uid[by_label["Will you now or in the future require sponsorship for employment visa status in the United States?"]]
        self.assertEqual(us_spon["answer"], "No")
        self.assertTrue(us_spon["can_merge"])
        diff_opts = by_uid[by_label["Do you need visa sponsorship?"]]
        self.assertEqual(diff_opts["answer"], "No")
        self.assertFalse(diff_opts["can_merge"])

    def test_draft_answers_validates_options_placeholders_and_redacts_traces(self):
        self.bank.remember(JOB, [
            q.question(JOB, "Why Example?"),
            q.question(JOB, "Preferred languages", ["Python", "Go", "Rust"], True, "multi"),
            q.question(JOB, "GitHub URL"),
            q.question(JOB, "Relocation willingness", ["Yes", "No"], True, "choice"),
        ])
        by_label = {g["forms"][0]["label"]: g["id"] for g in self.bank.groups()}
        groups = self.bank.groups()

        @contextmanager
        def fake_session(*args, **kwargs):
            yield ("http://127.0.0.1:18293/v1", "tok")

        def fake_request(port, method, path, token, payload=None, timeout=120):
            reply = json.dumps({"answers": [
                {"id": by_label["Why Example?"],
                 "answer": "I built distributed Python services and want to bring that to Example.",
                 "reason": "From résumé bullets"},
                {"id": by_label["Preferred languages"],
                 "answer": ["python", "Go"],
                 "reason": "From résumé skills"},
                # Must be rejected by domain guard (LinkedIn URL in GitHub field):
                {"id": by_label["GitHub URL"],
                 "answer": "https://linkedin.com/in/someone",
                 "reason": "Wrong domain"},
                # Must be rejected by option validation:
                {"id": by_label["Relocation willingness"],
                 "answer": "Maybe [Company]",
                 "reason": "Invalid choice"},
            ]})
            return 200, {"choices": [{"message": {"content": reply}}]}

        with patch("inference.session", fake_session), patch("inference._request", fake_request):
            drafted = q.draft_answers(
                groups,
                profile={"city": "Austin, TX", "country": "United States"},
                resume_bullets=["Built distributed Python and Go services."],
                jobs_by_id={JOB["id"]: dict(JOB, description="Backend Python/Go role.")},
                cfg={"port": 18293, "trace_logging": False},
            )

        by_id = {d["id"]: d for d in drafted}
        self.assertEqual(set(by_id), {by_label["Why Example?"], by_label["Preferred languages"]})
        self.assertEqual(by_id[by_label["Preferred languages"]]["answer"], ["Python", "Go"])

    def test_suggest_matches_shortlists_large_known_libraries(self):
        # Populate 12 known questions so shortlisting activates (> 8 known).
        known_qs = [
            q.question(JOB, "Will you require visa sponsorship (e.g., H-1B)?", ["Yes", "No"], True, "choice"),
        ] + [q.question(JOB, f"Custom essay prompt {i}") for i in range(11)]
        self.bank.remember(JOB, known_qs)
        self.bank.remember(OTHER, [
            q.question(OTHER, "Will you now or in the future require sponsorship for employment visa status in the United States?",
                       ["Yes", "No"], True, "choice"),
        ])
        by_label = {g["forms"][0]["label"]: g["id"] for g in self.bank.groups()}
        for lbl, gid in by_label.items():
            if lbl.startswith("Custom essay"):
                self.bank.save(gid, "Essay answer")
        self.bank.save(by_label["Will you require visa sponsorship (e.g., H-1B)?"], "No")
        groups = self.bank.groups()

        seen_known_counts = []

        @contextmanager
        def fake_session(*args, **kwargs):
            yield ("http://127.0.0.1:18293/v1", "tok")

        def fake_request(port, method, path, token, payload=None, timeout=120):
            user = json.loads(payload["messages"][1]["content"])
            seen_known_counts.append(len(user["known"]))
            kid = user["known"][0]["id"]
            uid = user["unanswered"][0]["id"]
            reply = json.dumps({"matches": [{"unanswered_id": uid, "known_id": kid, "reason": "Same US visa sponsorship"}]})
            return 200, {"choices": [{"message": {"content": reply}}]}

        with patch("inference.session", fake_session), patch("inference._request", fake_request):
            matches = q.suggest_matches(groups, cfg={"port": 18293, "trace_logging": False})

        self.assertEqual(len(seen_known_counts), 1)
        self.assertLessEqual(seen_known_counts[0], 6)
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["answer"], "No")
        self.assertTrue(matches[0]["can_merge"])

    def test_profile_url_domain_guard(self):
        with TemporaryDirectory() as directory:
            bank = q.Bank(Path(directory) / "answers.sqlite3")
            bank.remember(JOB, [
                q.question(JOB, "Link to your Github profile"),
                q.question(JOB, "Link to your LinkedIn profile"),
            ])
            ids = {g["forms"][0]["alias"]: g["id"] for g in bank.groups()}
            with self.assertRaises(ValueError):
                bank.save(ids["github"], "https://www.linkedin.com/in/example")
            with self.assertRaises(ValueError):
                bank.save(ids["linkedin"], "https://github.com/example")
            bank.save(ids["github"], "https://github.com/example")
            bank.save(ids["linkedin"], "https://www.linkedin.com/in/example")
            saved = {g["forms"][0]["alias"]: g["answer"] for g in bank.groups()}
            self.assertEqual(saved["github"], "https://github.com/example")
            self.assertEqual(saved["linkedin"], "https://www.linkedin.com/in/example")


if __name__ == "__main__":
    unittest.main()

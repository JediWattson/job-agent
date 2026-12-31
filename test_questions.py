from pathlib import Path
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


if __name__ == "__main__":
    unittest.main()

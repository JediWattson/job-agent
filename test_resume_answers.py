import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import candidate
import questions as q

JOB = dict(id="greenhouse/example/123", company="Example", source="greenhouse/example",
           title="Engineer", location="United States")
RESUME = """Sample Person
Florida, USA | example@example.com | github.com/exampleperson
Professional Summary
Software engineer with experience building video applications.

Professional Experience
Older Inc — Engineer | Feb 2019 – Dec 2021
• Built an inventory tracking application for the finance team.
Later Inc — Senior Engineer | Feb 2022 – Aug 2024
• Created and maintained dashboards for the sales organization.

Independent Projects
Side project — Engineer | Mar 2025 – Present
"""


class ResumeAnswers(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        directory = Path(folder.name)
        self.profile = directory / "profile.json"
        self.profile.write_text(json.dumps(candidate.extract(RESUME)[0]))
        self.bank = q.Bank(directory / "answers.sqlite3")

    def test_explicit_and_missing_facts(self):
        labels = ["Preferred First Name", "Current company (if applicable)",
                  "Please provide the name of your current (or most recent) company",
                  "What country and time zone are you based in?", "What country are you based in?",
                  "Are you legally authorized to work in the United States?",
                  "Will you need sponsorship?", "LinkedIn Profile", "GitHub", "Anything else you'd like to share?"]
        self.bank.remember(JOB, [q.question(JOB, label) for label in labels])
        g = {r["forms"][0]["label"]:r for r in self.bank.groups()}
        self.assertEqual(g[labels[0]]["answer"], "Sample")
        self.assertEqual(g[labels[2]]["answer"], "Later Inc")
        self.assertEqual(g[labels[3]]["prefix"], "United States, ")
        self.assertEqual(g[labels[4]]["answer"], "United States")
        self.assertEqual(g[labels[8]]["answer"], "https://github.com/exampleperson")
        self.assertIn("video applications", g[labels[9]]["suggestion"])
        for idx in (1,3,5,6,7,9):
            self.assertIsNone(g[labels[idx]]["answer"])

    def test_overrides_and_suppression(self):
        prompt = q.question(JOB, "Preferred First Name")
        self.bank.remember(JOB,[prompt])
        group = self.bank.groups()[0]
        self.assertIn("evidence", group)
        self.bank.save(group["id"], "Edited")
        self.bank.remember(JOB,[prompt])
        self.assertEqual(self.bank.groups()[0]["answer"], "Edited")
        self.bank.save(group["id"], None)
        self.assertIsNone(q.Bank(self.bank.path).groups()[0]["answer"])

    def test_updated_profile_changes_derived_answers(self):
        self.bank.remember(JOB,[q.question(JOB,"GitHub",description="Provide your GitHub username.")])
        self.assertEqual(self.bank.groups()[0]["answer"], "exampleperson")
        self.profile.write_text("{}")
        self.assertIsNone(self.bank.groups()[0]["answer"])

    def test_prompt_description_is_part_of_matching(self):
        first = q.question(JOB, "Tell us more", description="Which project did you lead?")
        next_one = q.question(JOB, "Tell us more", description="What would you change?")
        self.bank.remember(JOB, [first])
        self.bank.save(self.bank.groups()[0]["id"], "Past experience")
        self.bank.remember(JOB, [next_one])
        self.assertIsNone(self.bank.groups({JOB["id"]})[0]["answer"])

    @patch("questions.requests.get")
    def test_checkbox_round_trip(self, get):
        self.assertIsNone(q.question(JOB, "By checking this box, I confirm I read the policy.", ["Yes"], True, "multi"))
        get.return_value.json.return_value = {"id":123, "questions":[{
            "label":"How did you hear about this job?", "description":"<p>Select all that apply</p>",
            "fields":[dict(type="multi_value_multi_select",values=[{"label":"Other"},{"label":"Web"}])]}]}
        item, = q.greenhouse(JOB)
        self.assertEqual(item["description"], "Select all that apply")
        self.bank.remember(JOB,[item])
        number = self.bank.groups()[0]["id"]
        for bad in ["Other", [], ["Web","Web"], ["No"]]:
            with self.assertRaises(ValueError):
                self.bank.save(number, bad)
        values = ["Web", "Other"]
        self.bank.save(number, values)
        self.assertEqual(q.Bank(self.bank.path).groups()[0]["answer"], values)
        self.bank.save(number, None)
        self.assertIsNone(self.bank.groups()[0]["answer"])

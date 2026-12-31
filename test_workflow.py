import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import browser
import candidate
import jobs
import tracking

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


if __name__ == "__main__":
    unittest.main()

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import boards
import inference
import jobs

SEARCH = dict(roles="developer", exclude="intern", regions="USA", remote=True, floor=100000, skills="React")
ROW = dict(id="ashby/example/1", title="Web developer", location="Remote USA", ceiling=0,
           source="ashby/example", description="React dashboard", date="2026-01-01")


class JobTests(unittest.TestCase):
    def test_snapshot_replaces_and_deduplicates(self):
        with TemporaryDirectory() as d:
            db = Path(d) / "cache.db"
            jobs.save([ROW, ROW], db)
            self.assertEqual(jobs.snapshot(db), [ROW])
            jobs.save([], db)
            self.assertEqual(jobs.snapshot(db), [])

    @patch("boards.fetch", side_effect=TimeoutError)
    def test_unreachable_board(self, fetch):
        data, errors = boards.refresh([ROW], {"ashby": ["example"]})
        self.assertTrue(errors)
        self.assertTrue(data[0]["stale"])
        self.assertEqual(jobs.shortlist(data, SEARCH), [])

    def test_keyword_ranking_and_unknown_pay(self):
        rows = [dict(ROW, location="Remote UK"), dict(ROW, title="Intern developer"),
                dict(ROW, title="React developer"), ROW, dict(ROW, location="USA")]
        ranked = jobs.shortlist(rows, SEARCH)
        self.assertEqual([r["score"] for r in ranked], [3, 1])
        self.assertTrue(all(r["pay_review"] for r in ranked))

    @patch("boards.requests.get")
    def test_hybrid_flag(self, get):
        get.return_value.json.return_value = {"jobs": [dict(id="123", location="USA",
            title="Web developer", isRemote=True, workplaceType="Hybrid",
            applyUrl="https://example.org/jobs/123")]}
        self.assertEqual(jobs.shortlist(boards.fetch("ashby", "example"), SEARCH), [])

    def test_refuse_missing_evidence(self):
        with self.assertRaises(ValueError):
            inference.compose(json.dumps({"evidence":[3]}), {1:"A verified achievement"}, {})


if __name__ == "__main__":
    unittest.main()

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

import boards
import harness
import inference
import jobs
import tracking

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

    def test_us_region_matches_states_and_cities_without_false_positives(self):
        us_search = dict(SEARCH, regions="US", remote=False)
        yes = ["San Francisco, CA", "Austin, TX; Boston, MA", "Atlanta, Georgia · Remote",
               "Washington, DC", "Chicago", "New York City", "Remote (US)"]
        no = ["London, UK", "Remote in Germany", "Toronto, CA", "Dublin, Ireland", "Berlin, Germany"]
        for loc in yes:
            self.assertIsNotNone(boards.rank(dict(ROW, location=loc), us_search), loc)
        for loc in no:
            self.assertIsNone(boards.rank(dict(ROW, location=loc), us_search), loc)

    @patch("boards.requests.get")
    def test_hybrid_flag(self, get):
        get.return_value.json.return_value = {"jobs": [dict(id="123", location="USA",
            title="Web developer", isRemote=True, workplaceType="Hybrid",
            applyUrl="https://example.org/jobs/123")]}
        self.assertEqual(jobs.shortlist(boards.fetch("ashby", "example"), SEARCH), [])

    def test_refuse_missing_evidence(self):
        with self.assertRaises(ValueError):
            inference.compose(json.dumps({"evidence":[3]}), {1:"A verified achievement"}, {})


class ModelRuntimeTests(unittest.TestCase):
    def test_ask_thinking_options(self):
        cfg = {"max_tokens": 512, "max_iterations": 4, "thinking_budget": 768}
        tokens, overrides = harness.build_agent_options(cfg, think=True)
        self.assertEqual(tokens, 2048)
        self.assertEqual(overrides["temperature"], 0.6)
        self.assertEqual(overrides["extra_body"]["top_k"], 20)
        self.assertEqual(
            overrides["extra_body"]["chat_template_kwargs"],
            {"enable_thinking": True, "thinking_budget": 768},
        )

        tokens_off, overrides_off = harness.build_agent_options(cfg, think=False)
        self.assertEqual(tokens_off, 512)
        self.assertEqual(overrides_off["temperature"], 0.0)
        self.assertFalse(overrides_off["extra_body"]["chat_template_kwargs"]["enable_thinking"])

    def test_warm_server_reused_for_batch_draft_and_unloads(self):
        seen_bodies = []
        token = "secret-test-token"
        unloaded = threading.Event()

        class StubHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _reply(self, code, payload):
                raw = json.dumps(payload).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                if self.headers.get("Authorization") != f"Bearer {token}":
                    return self._reply(403, {"error": "Forbidden"})
                self._reply(200, {"status": "ok", "service": "job-agent-mlx",
                                  "model": "qwen35-9b", "loaded": True})

            def do_POST(self):
                if self.headers.get("Authorization") != f"Bearer {token}":
                    return self._reply(403, {"error": "Forbidden"})
                size = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(size)) if size else {}
                if self.path == "/unload":
                    self._reply(200, {"unloaded": True})
                    unloaded.set()
                    threading.Thread(target=self.server.shutdown, daemon=True).start()
                    return
                seen_bodies.append(body)
                reply = json.dumps({
                    "evidence": [1, 2],
                    "gap": "Verify cloud deployment experience.",
                    "interest": "I enjoy building reliable frontend dashboards.",
                    "contribution": "I would audit the existing component state flows first.",
                })
                self._reply(200, {"choices": [{"message": {"content": reply}}]})

        with TemporaryDirectory() as tmp, ThreadingHTTPServer(("127.0.0.1", 0), StubHandler) as server:
            data = Path(tmp)
            db = data / "jobs.sqlite3"
            port = server.server_port
            (data / "mlx-server.json").write_text(json.dumps({
                "pid": 999999, "port": port, "model": "qwen35-9b", "token": token,
            }))
            (data / "resume.txt").write_text(
                "- Built React dashboards for internal analytics teams.\n"
                "- Maintained Python APIs and SQLite reporting pipelines.\n"
            )
            listings = [
                dict(ROW, id="ashby/example/1", company="Example"),
                dict(ROW, id="ashby/example/2", company="Example", title="Platform developer"),
            ]
            jobs.save(listings, db)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                cfg = {"port": port, "idle_seconds": 300, "think": True,
                       "context_length": 65536, "max_tokens": 2048, "max_iterations": 4}
                orig_snapshot = jobs.snapshot
                with patch.multiple(jobs, DATA=data, DB=db,
                                    snapshot=lambda path=None: orig_snapshot(db if path is None else path),
                                    settings=lambda: {"model": cfg, "search": SEARCH, "boards": {}}):
                    results = jobs.draft_jobs(["ashby/example/1", "ashby/example/2"])
                self.assertEqual(set(results), {"ashby/example/1", "ashby/example/2"})
                self.assertEqual(len(seen_bodies), 2)
                self.assertTrue(all(
                    b["chat_template_kwargs"] == {"enable_thinking": False} for b in seen_bodies
                ))
                self.assertEqual(set(tracking.current(db)), {"ashby/example/1", "ashby/example/2"})
                self.assertTrue(inference.warm_status(cfg, data))
                self.assertTrue(inference.unload_server(data))
                self.assertTrue(unloaded.wait(2.0))
                self.assertFalse((data / "mlx-server.json").exists())
            finally:
                server.shutdown()
                thread.join()


if __name__ == "__main__":
    unittest.main()

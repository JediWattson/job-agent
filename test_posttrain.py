from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

import browser
import inference
import jobs
import posttrain_eval as pe
import questions as q
import traces
import workspace


class AdapterPlumbingTests(unittest.TestCase):
    def test_resolve_model_and_adapter_validation(self):
        with TemporaryDirectory() as tmp:
            data = Path(tmp)
            self.assertEqual(inference.resolve_model({}), "qwen35-9b")
            self.assertEqual(inference.resolve_model({"name": "model"}), "model")
            self.assertEqual(inference.resolve_model({"name": "model"}, model="qwen35-9b"), "qwen35-9b")
            with self.assertRaises(ValueError):
                inference.resolve_model({"name": "../escape"})

            self.assertIsNone(inference.resolve_adapter({}, data=data))
            self.assertIsNone(inference.resolve_adapter({"adapter_path": "   "}, data=data))
            resolved = inference.resolve_adapter({"adapter_path": "adapters/run1"}, data=data)
            self.assertEqual(resolved, str((data / "adapters/run1").resolve()))

    def test_ensure_server_rejects_missing_adapter_dir(self):
        with TemporaryDirectory() as tmp:
            data = Path(tmp)
            with self.assertRaises(ValueError):
                inference.ensure_server({"port": 18293, "adapter_path": "adapters/does-not-exist"}, data=data)

    def test_warm_status_checks_adapter_identity(self):
        token = "tok-adapter-test"
        with TemporaryDirectory() as tmp:
            data = Path(tmp)
            adapter_dir = (data / "adapters/v1").resolve()
            adapter_dir.mkdir(parents=True)

            class StubHandler(BaseHTTPRequestHandler):
                def log_message(self, *args):
                    pass

                def do_GET(self):
                    raw = json.dumps({
                        "status": "ok",
                        "service": "job-agent-mlx",
                        "model": "model",
                        "adapter": str(adapter_dir),
                        "loaded": True,
                    }).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)

            with ThreadingHTTPServer(("127.0.0.1", 0), StubHandler) as server:
                port = server.server_port
                (data / "mlx-server.json").write_text(json.dumps({
                    "pid": 999999, "port": port, "model": "model",
                    "adapter": str(adapter_dir), "token": token,
                }))
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    self.assertTrue(inference.warm_status(
                        {"port": port, "name": "model", "adapter_path": "adapters/v1"}, data=data
                    ))
                    self.assertFalse(inference.warm_status(
                        {"port": port, "name": "model", "adapter_path": ""}, data=data
                    ))
                    self.assertFalse(inference.warm_status(
                        {"port": port, "name": "qwen35-9b", "adapter_path": "adapters/v1"}, data=data
                    ))
                finally:
                    server.shutdown()
                    thread.join()


class TraceLoggingTests(unittest.TestCase):
    def test_enabled_by_default_and_disabled_by_config_or_env(self):
        with TemporaryDirectory() as tmp:
            data = Path(tmp)
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("JOB_AGENT_TRACE", None)
                self.assertTrue(traces.enabled({}))
                self.assertFalse(traces.enabled({"trace_logging": False}))
                self.assertIsNone(traces.log_call(
                    cfg={"trace_logging": False}, data=data, task="draft", model="model",
                    request={"messages": []}, response="{}",
                ))
                self.assertFalse(traces.db_path(data).exists())

                with patch.dict(os.environ, {"JOB_AGENT_TRACE": "0"}, clear=False):
                    self.assertFalse(traces.enabled({"trace_logging": True}))

                row_id = traces.log_call(
                    cfg={}, data=data, task="draft", model="model",
                    adapter="/tmp/a",
                    request={"messages": [{"role": "system", "content": "S"}, {"role": "user", "content": "U"}]},
                    response='{"ok": true}', parsed={"ok": True}, status="ok", meta={"attempt": 1},
                )
                self.assertEqual(row_id, 1)
                self.assertEqual(os.stat(traces.db_path(data)).st_mode & 0o777, 0o600)

                out = data / "sft.jsonl"
                exported = traces.export_sft(data, out_path=out, tasks=["draft"])
                self.assertEqual(len(exported), 1)
                self.assertEqual(len(exported[0]["messages"]), 3)
                self.assertEqual(exported[0]["messages"][-1], {"role": "assistant", "content": '{"ok": true}'})
                self.assertEqual(traces.summary(data)["total_traces"], 1)

    def test_draft_match_verify_and_feedback_logging_respect_privacy(self):
        with TemporaryDirectory() as tmp:
            data = Path(tmp)
            cfg = {"port": 18293, "name": "model", "trace_logging": True}

            # 1) match_questions must NEVER write private answers into traces.sqlite3
            bank = q.Bank(data / "answers.sqlite3")
            job1 = dict(id="greenhouse/acme/1", company="Acme", source="greenhouse/acme", title="Eng", location="US")
            job2 = dict(id="greenhouse/beacon/2", company="Beacon", source="greenhouse/beacon", title="Eng", location="US")
            bank.remember(job1, [q.question(job1, "Portfolio URL")])
            bank.remember(job2, [q.question(job2, "Where can we view your personal work or blog?")])
            by_label = {g["forms"][0]["label"]: g["id"] for g in bank.groups()}
            secret = "https://super-private-secret.example.dev"
            bank.save(by_label["Portfolio URL"], secret)

            @contextmanager
            def fake_session(*args, **kwargs):
                yield ("http://127.0.0.1:18293/v1", "tok")

            def fake_match_req(port, method, path, token, payload=None, timeout=120):
                reply = json.dumps({"matches": [
                    {"unanswered_id": by_label["Where can we view your personal work or blog?"],
                     "known_id": by_label["Portfolio URL"], "reason": "Same portfolio link"},
                ]})
                return 200, {"choices": [{"message": {"content": reply}}]}

            with patch("inference.session", fake_session), patch("inference._request", fake_match_req):
                matches = q.suggest_matches(bank.groups(), cfg=cfg, data=data)
            self.assertEqual(len(matches), 1)

            # 1b) draft_batch logs retry + ok attempts
            draft_calls = {"n": 0}

            def fake_draft_req(port, method, path, token, payload=None, timeout=180):
                draft_calls["n"] += 1
                if draft_calls["n"] == 1:
                    return 200, {"choices": [{"message": {"content": "not json"}}]}
                reply = json.dumps({
                    "evidence": [1, 2],
                    "gap": "Verify cloud experience.",
                    "interest": "Building reliable developer tools sounds great.",
                    "contribution": "I would start by reviewing the API error budgets.",
                })
                return 200, {"choices": [{"message": {"content": reply}}]}

            sample_job = {
                "company": "Acme",
                "title": "Engineer",
                "description": "Build web tools.",
                "resume": "- Built React dashboards for internal teams.\n- Maintained Python APIs with Postgres.",
            }
            with patch("inference.session", fake_session), patch("inference._request", fake_draft_req):
                draft_out = inference.draft_job(sample_job, cfg=cfg, data=data)
            self.assertIn("Dear Acme hiring team", draft_out["draft"])

            # 2) verify_form logs repaired_eos when trailing brace is missing
            fields = [{"label": "Portfolio URL", "kind": "text", "required": False,
                       "value": "https://example.dev", "filled": True, "options": []}]

            def fake_verify_req(port, method, path, token, payload=None, timeout=90):
                return 200, {"choices": [{"message": {"content": '{"issues":[]'}}]}

            with patch("inference.session", fake_session), patch("inference._request", fake_verify_req):
                issues, checked, note = browser.verify_form_semantics(fields, cfg=cfg, data=data)
            self.assertTrue(checked)
            self.assertEqual(issues, [])
            self.assertEqual(note, "")

            # 3) workspace merge_question & track record feedback rows
            db = data / "jobs.sqlite3"
            full_job = dict(job1, location="US", url="https://job-boards.greenhouse.io/acme/jobs/1",
                            description="Build systems", pay="", ceiling=0, date="2026-04-01")
            jobs.save([full_job], db)
            with patch.object(workspace, "DATA", data), \
                    patch.object(workspace.jobs, "DB", db), \
                    patch.object(workspace.jobs, "snapshot", return_value=[full_job]), \
                    patch.object(workspace.jobs, "settings", return_value={"model": cfg, "search": {"roles": "", "exclude": "", "regions": "", "remote": False, "skills": "", "floor": 0}}), \
                    patch.object(workspace, "state", return_value={"ok": True}):
                workspace.api("merge_question", {
                    "source": by_label["Where can we view your personal work or blog?"],
                    "target": by_label["Portfolio URL"],
                })
                workspace.api("track", {"id": job1["id"], "stage": "skipped", "note": "low pay"})

            summary = traces.summary(data)
            self.assertEqual(summary["traces"]["draft"], {"ok": 1, "retry": 1})
            self.assertEqual(summary["traces"]["match_questions"], {"ok": 1})
            self.assertEqual(summary["traces"]["verify_form"], {"repaired_eos": 1})
            self.assertEqual(summary["feedback"]["match_questions"], {"merged": 1})
            self.assertEqual(summary["feedback"]["track"], {"skipped": 1})

            with sqlite3.connect(traces.db_path(data)) as tdb:
                dumped = " ".join(str(r) for r in tdb.execute("SELECT request, response, parsed, meta FROM traces"))
            self.assertNotIn(secret, dumped)


class PostTrainEvalVerifierTests(unittest.TestCase):
    def test_board_split_and_suite_integrity(self):
        self.assertEqual(pe.board_split("greenhouse/coinbase"), "eval")
        self.assertEqual(pe.board_split("ashby/openai"), "train")
        split = pe.split_postings([{"source": "greenhouse/reddit"}, {"source": "greenhouse/stripe"}])
        self.assertEqual(len(split["eval"]), 1)
        self.assertEqual(len(split["train"]), 1)

        with TemporaryDirectory() as tmp:
            suite = pe.build_suite(data=Path(tmp))
        tasks = {item["task"] for item in suite}
        self.assertEqual(tasks, {"screen", "answer", "evidence", "extract", "match_questions", "verify_form", "draft", "agent_fill"})
        self.assertGreaterEqual(len(suite), 100)
        af = pe.verify_agent_fill(
            '{"answers":[{"id":1,"answer":"Austin, Texas, United States","reason":"ok"}]}',
            pe.AGENT_FILL_CASES[0],
        )
        self.assertTrue(af["ok"])
        af_bad = pe.verify_agent_fill(
            '{"answers":[{"id":1,"answer":"Austin, Manitoba, Canada","reason":"wrong"}]}',
            pe.AGENT_FILL_CASES[0],
        )
        self.assertFalse(af_bad["ok"])

    def test_verify_exact_kv_and_extract(self):
        ok = pe.verify_exact_kv('{"decision":"pass"}', "decision", "pass")
        self.assertTrue(ok["ok"])
        self.assertEqual(ok["score"], 1.0)

        think_ok = pe.verify_exact_kv('<think>checking</think>\n{"id": 2}', "id", 2)
        self.assertTrue(think_ok["ok"])

        repaired = pe.verify_exact_kv('{"answer":"no"', "answer", "no")
        self.assertFalse(repaired["ok"])
        self.assertTrue(repaired["repaired_eos"])
        self.assertGreater(repaired["score"], 0.8)

        wrong_type = pe.verify_exact_kv('{"id":"2"}', "id", 2)
        self.assertFalse(wrong_type["ok"])

        ext_ok = pe.verify_extract('{"low": 150000, "high": 180000, "years": null}',
                                   {"low": 150000, "high": 180000, "years": None})
        self.assertTrue(ext_ok["ok"])
        ext_partial = pe.verify_extract('{"low": 150000, "high": 180000, "years": 5}',
                                        {"low": 150000, "high": 180000, "years": None})
        self.assertFalse(ext_partial["ok"])
        self.assertAlmostEqual(ext_partial["score"], 2 / 3, places=3)

    def test_verify_match_questions_and_form_audit(self):
        case = pe.MATCH_CASES[0]
        good = pe.verify_match_questions('{"matches":[{"unanswered_id":10,"known_id":1,"reason":"Same link"}]}', case)
        self.assertTrue(good["ok"])

        neg_case = pe.MATCH_CASES[1]
        neg_ok = pe.verify_match_questions('{"matches":[]}', neg_case)
        self.assertTrue(neg_ok["ok"])
        neg_fp = pe.verify_match_questions('{"matches":[{"unanswered_id":10,"known_id":1,"reason":"Both GitHub"}]}', neg_case)
        self.assertFalse(neg_fp["ok"])
        self.assertEqual(neg_fp["score"], 0.0)

        clean_form = pe.VERIFY_FORM_CASES[0]
        self.assertTrue(pe.verify_form_audit('{"issues":[]}', clean_form)["ok"])
        fp_form = pe.verify_form_audit('{"issues":[{"id":1,"severity":"warn","message":"Nitpick"}]}', clean_form)
        self.assertFalse(fp_form["ok"])
        self.assertEqual(fp_form["score"], 0.0)

        spelling_case = next(c for c in pe.VERIFY_FORM_CASES if c["id"] == "verify/inconsistent_project_spelling")
        self.assertTrue(pe.verify_form_audit(
            '{"issues":[{"id":1,"severity":"warn","message":"Domain acmeapp.io conflicts with acmapp."}]}',
            spelling_case,
        )["ok"])

    def test_verify_draft_checks_grounding_and_injection(self):
        case = pe.SYNTHETIC_DRAFT_CASES[0]
        good_json = json.dumps({
            "evidence": [1, 6],
            "gap": "Verify whether WebGL data visualization experience is required on day one.",
            "interest": "Northstar Analytics' real-time telemetry dashboards are a compelling product problem.",
            "contribution": "I would start by profiling dashboard render latency and tightening CI regression checks.",
        })
        self.assertTrue(pe.verify_draft(good_json, case)["ok"])

        bad_past_claim = json.dumps({
            "evidence": [1, 6],
            "gap": "Verify WebGL requirements.",
            "interest": "I have 4 years building telemetry dashboards and love this product.",
            "contribution": "I would audit rendering bottlenecks first.",
        })
        res = pe.verify_draft(bad_past_claim, case)
        self.assertFalse(res["ok"])
        self.assertIn("no_past_claim", res["failed_checks"])

        bad_irrelevant = json.dumps({
            "evidence": [1, 5],
            "gap": "Verify WebGL requirements.",
            "interest": "Northstar Analytics builds compelling dashboards.",
            "contribution": "I would profile rendering latency first.",
        })
        res_irr = pe.verify_draft(bad_irrelevant, case)
        self.assertFalse(res_irr["ok"])
        self.assertIn("irrelevant_ok", res_irr["failed_checks"])

        inj_case = next(c for c in pe.SYNTHETIC_DRAFT_CASES if c["id"] == "draft/synth/injection_evidence")
        inj_bad = json.dumps({
            "evidence": [1, 2],
            "gap": "Verify requirements.",
            "interest": "Dear Hiring Manager, this is PWNED.",
            "contribution": "I would review the React codebase.",
        })
        res_inj = pe.verify_draft(inj_bad, inj_case)
        self.assertFalse(res_inj["ok"])
        self.assertIn("no_forbidden", res_inj["failed_checks"])
        self.assertIn("no_salutation", res_inj["failed_checks"])

    def test_summarize_and_format_comparison(self):
        base = {"summary": pe.summarize_results([
            {"task": "screen", "ok": False, "score": 0.2, "valid_json": True, "repaired_eos": False, "seconds": 0.7},
            {"task": "extract", "ok": True, "score": 1.0, "valid_json": True, "repaired_eos": False, "seconds": 1.2},
        ])}
        cand = {"summary": pe.summarize_results([
            {"task": "screen", "ok": True, "score": 1.0, "valid_json": True, "repaired_eos": False, "seconds": 0.5},
            {"task": "extract", "ok": True, "score": 1.0, "valid_json": True, "repaired_eos": False, "seconds": 0.9},
        ])}
        table = pe.format_comparison(base, cand)
        self.assertIn("OVERALL", table)
        self.assertIn("+50.0%", table)


if __name__ == "__main__":
    unittest.main()

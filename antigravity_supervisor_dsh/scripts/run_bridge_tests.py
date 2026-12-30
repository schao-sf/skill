#!/usr/bin/env python3
"""Standard-library bridge & baseline tests. Run: python -X utf8 -B scripts/run_bridge_tests.py"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import baseline as bl
import dsh_worker as w


class ScanEventsTests(unittest.TestCase):
    def test_real_event_shapes_and_telemetry(self):
        rows = [
            {"type": "session", "sessionId": "session-x", "cwd": "C:/x"},
            {"type": "status", "phase": "turn_start", "turn": 1},
            {"type": "status", "phase": "step_start", "turn": 1, "step": 1},
            {"type": "tool_call", "callId": "c1", "tool": "write", "input": {"file_path": "a.txt", "content": "SECRET"}},
            {
                "type": "tool_result",
                "callId": "c1",
                "status": "error",
                "result": "denied",
                "error": {"name": "FsError", "code": "FS_SANDBOX_DENIED"},
            },
            {
                "type": "status",
                "phase": "step_end",
                "turn": 1,
                "step": 1,
                "usage": {"inputTokens": 100, "outputTokens": 20, "cacheReadTokens": 50, "cacheWriteTokens": 0, "totalTokens": 170},
            },
            {"type": "status", "phase": "step_start", "turn": 1, "step": 2},
            {
                "type": "status",
                "phase": "step_end",
                "turn": 1,
                "step": 2,
                "usage": {"inputTokens": 30, "outputTokens": 10, "cacheReadTokens": 100, "cacheWriteTokens": 0, "totalTokens": 140},
            },
            {"type": "final", "sessionId": "session-x", "reason": {"kind": "completed"}, "text": "ok ✅"},
        ]
        raw_lines = [json.dumps(r, ensure_ascii=False) for r in rows]
        got = w.scan_events(raw_lines)
        self.assertEqual(got["sessionId"], "session-x")
        self.assertEqual(got["cwd"], "C:/x")
        self.assertEqual(got["turns"], 1)
        self.assertEqual(got["steps"], 2)
        self.assertEqual(got["tools"], ["write"])
        self.assertEqual(got["toolCallCount"], 1)
        self.assertEqual(got["toolErrorCount"], 1)
        self.assertEqual(got["toolErrorCodes"], ["FS_SANDBOX_DENIED"])
        self.assertEqual(got["usage"]["totalTokens"], 310)
        self.assertEqual(got["usage"]["inputTokens"], 130)
        self.assertEqual(got["reason"], "completed")
        self.assertEqual(got["text"], "ok ✅")
        self.assertTrue(got["finalTextNonEmpty"])
        self.assertEqual(got["malformedLines"], 0)

        digest = w.digest_events(raw_lines)
        dumped = json.dumps(digest, ensure_ascii=False)
        self.assertNotIn("SECRET", dumped)
        self.assertIn("FS_SANDBOX_DENIED", dumped)
        self.assertIn("file_path", dumped)

    def test_no_final_and_error(self):
        got = w.scan_events(["not json", json.dumps({"type": "error", "message": "boom"})])
        self.assertFalse(got["hasFinal"])
        self.assertEqual(got["malformedLines"], 1)
        self.assertEqual(got["error"], "boom")
        self.assertIsNone(got["usage"])

    def test_error_reason_captured_from_final(self):
        got = w.scan_events([
            json.dumps({
                "type": "final",
                "reason": {"kind": "error", "error": {"code": "X", "message": "stream failed"}},
                "text": "",
            })
        ])
        self.assertEqual(got["reason"], "error")
        self.assertEqual(got["error"], "stream failed")
        self.assertTrue(got["hasFinal"])

    def test_empty_final_text_is_flagged(self):
        got = w.scan_events([json.dumps({"type": "final", "reason": {"kind": "completed"}, "text": ""})])
        self.assertTrue(got["hasFinal"])
        self.assertEqual(got["reason"], "completed")
        self.assertFalse(got["finalTextNonEmpty"])

    def test_tool_result_completed_is_not_execution_completion(self):
        got = w.scan_events([json.dumps({"type": "tool_result", "callId": "c", "status": "completed"})])
        self.assertFalse(got["hasFinal"])


class RouteAndWindowTests(unittest.TestCase):
    def test_missing_log_is_unverified(self):
        self.assertEqual(w.route_check(None), "UNVERIFIED")
        self.assertEqual(w.route_check({"observations": []}), "UNVERIFIED")

    def test_verified_matches_all_observed_requests(self):
        x = {"provider": "deepseek-official", "model": "deepseek-v4.1-flash", "reasoningEffort": "max"}
        self.assertEqual(w.route_check({"observations": [x]}), "VERIFIED")
        self.assertEqual(
            w.route_check(
                {"observations": [x]},
                {"provider": "deepseek-official", "model": "deepseek-v4.1-flash", "reasoning_effort": "max"},
            ),
            "VERIFIED",
        )
        self.assertEqual(
            w.route_check(
                {"observations": [x]},
                {"provider": "deepseek-official", "model": "deepseek-v4.1-flash", "reasoning_effort": "high"},
            ),
            "MISMATCH",
        )

    def test_any_different_request_is_mismatch(self):
        x = {"provider": "deepseek-official", "model": "deepseek-v4.1-flash", "reasoningEffort": "high"}
        self.assertEqual(w.route_check({"observations": [x]}), "MISMATCH")
        self.assertEqual(w.route_check({"observations": [{**x, "reasoningEffort": "max"}, x]}), "MISMATCH")

    def test_since_ms_isolates_current_turn_in_continued_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            sid = "session-123"
            sdir = home / "sessions" / "--slug--" / sid
            sdir.mkdir(parents=True)
            events = [
                {"type": "session", "id": sid, "createdAt": 1000},
                {
                    "type": "request/header",
                    "seq": 1,
                    "time": 1100,
                    "data": {"header": {"config": {"provider": "deepseek-official", "model": "deepseek-v4.1-flash", "reasoningEffort": "max"}}},
                },
                {
                    "type": "request/header",
                    "seq": 2,
                    "time": 2200,
                    "data": {"header": {"config": {"provider": "deepseek-official", "model": "deepseek-v4.1-flash", "reasoningEffort": "low"}}},
                },
            ]
            (sdir / "session.v4.jsonl").write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")

            # Turn 2 started at t=2000 with explicit `fast` -> `low`: must ignore Turn 1 (`max`) and VERIFY `low`
            act_t2 = w.actual_route(home, sid, since_ms=2000)
            self.assertIsNotNone(act_t2)
            self.assertEqual(
                w.route_check(act_t2, {"provider": "deepseek-official", "model": "deepseek-v4.1-flash", "reasoning_effort": "low"}),
                "VERIFIED",
            )
            # Turn 3 started at t=3000 and crashed before making any request: must NOT spoof VERIFIED from earlier turns
            act_t3 = w.actual_route(home, sid, since_ms=3000)
            self.assertIsNone(act_t3)
            self.assertEqual(w.route_check(act_t3), "UNVERIFIED")


class PathAndEffortTests(unittest.TestCase):
    def test_windows_case_and_slash_cwd_normalization(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = str(Path(tmp).resolve())
            lower_slash = p.replace("\\", "/").lower()
            upper_back = p.upper()
            self.assertTrue(w.dirs_match(lower_slash, upper_back))
            self.assertFalse(w.dirs_match(None, p))
            self.assertFalse(w.dirs_match(p, str(Path(tmp).parent)))

    def test_effort_aliases(self):
        self.assertEqual(w.resolve_effort("default"), "max")
        self.assertEqual(w.resolve_effort("strict"), "max")
        self.assertEqual(w.resolve_effort("fast"), "low")
        self.assertEqual(w.resolve_effort("auto", "read-only"), "high")
        self.assertEqual(w.resolve_effort("auto", "workspace-write"), "max")
        for concrete in ("off", "low", "high", "max"):
            self.assertEqual(w.resolve_effort(concrete), concrete)
        with self.assertRaises(ValueError):
            w.resolve_effort("turbo")


class ParseAndPrepTests(unittest.TestCase):
    def test_parser_defaults_and_aliases(self):
        a = w._parser().parse_args(["run", "--cwd", "x", "--task-file", "t", "--run-dir", "r"])
        self.assertEqual(a.permission_mode, "workspace-write")
        self.assertEqual(a.deepseek_api_key_env, "DEEPSEEK_API_KEY")
        self.assertEqual(a.effort, "max")
        self.assertEqual(a.timeout_sec, 900)
        self.assertIsNone(a.session)
        b = w._parser().parse_args(["run", "--cwd", "x", "--task-file", "t", "--run-dir", "r", "--effort", "fast"])
        self.assertEqual(b.effort, "fast")
        with self.assertRaises(SystemExit):
            w._parser().parse_args(["run", "--cwd", "x", "--task-file", "t", "--run-dir", "r", "--permission-mode", "write"])

    def test_base_url_requires_http_clean(self):
        self.assertEqual(w._validate_base_url("https://api.example.com/v1"), "https://api.example.com/v1")
        for bad in ["ftp://x", "https://u:p@x/v1", "https://x/v1?q=1", "https://x/v1#frag", "https:///v1"]:
            with self.assertRaises(ValueError):
                w._validate_base_url(bad)

    def test_existing_run_dir_is_not_reused(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp) / "task.txt"
            t.write_text("do it", encoding="utf-8")
            run_dir = Path(tmp) / "existing"
            run_dir.mkdir()
            a = w._parser().parse_args(["run", "--cwd", tmp, "--task-file", str(t), "--run-dir", str(run_dir)])
            with self.assertRaises(ValueError):
                w._prepare(a)
            self.assertEqual(w.main(["run", "--cwd", tmp, "--task-file", str(t), "--run-dir", str(run_dir)]), 1)

    def test_empty_task_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp) / "task.txt"
            t.write_text("  \n", encoding="utf-8")
            a = w._parser().parse_args(["run", "--cwd", tmp, "--task-file", str(t), "--run-dir", str(Path(tmp) / "new")])
            with self.assertRaises(ValueError):
                w._prepare(a)

    def test_patch_contains_route_without_secret(self):
        text = w._patch_text("", credentials=False)
        self.assertIn('model: "deepseek-v4.1-flash"', text)
        self.assertIn("reasoningEffort: max", text)
        self.assertNotIn("apiKey", text)
        self.assertNotIn("disabled: false", text)

    def test_patch_supports_explicit_effort_override(self):
        text = w._patch_text("https://api.example.com/v1", credentials=True, model="deepseek-v4.1-flash", effort="high")
        self.assertIn("reasoningEffort: high", text)
        self.assertIn('baseURL: "https://api.example.com/v1"', text)
        self.assertIn("disabled: false", text)

    def test_configured_base_url_reads_only_desktop_deepseek_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / "profiles" / "desktop").mkdir(parents=True)
            (home / "profiles" / "desktop" / "cordis.patch.yml").write_text(
                '- id: llm-deepseek\n  config:\n    baseURL: "https://gateway.example.com/v1"\n\n'
                "- id: credentials\n  config:\n    baseURL: https://not-this.example",
                encoding="utf-8",
            )
            self.assertEqual(w._configured_base_url(home), "https://gateway.example.com/v1")

    def test_configured_base_url_rejects_unsafe_or_non_deepseek(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / "profiles" / "desktop").mkdir(parents=True)
            (home / "profiles" / "desktop" / "cordis.patch.yml").write_text(
                "- id: llm-deepseek\n  config:\n    baseURL: https://user:pass@example.com/v1",
                encoding="utf-8",
            )
            self.assertEqual(w._configured_base_url(home), "")
            (home / "profiles" / "desktop" / "cordis.patch.yml").write_text(
                "- id: other\n  config:\n    baseURL: https://other.example.com/v1",
                encoding="utf-8",
            )
            self.assertEqual(w._configured_base_url(home), "")

    def test_pull_meta_answer_and_events_digest_with_unicode(self):
        with tempfile.TemporaryDirectory() as tmp:
            rd = Path(tmp) / "run"
            rd.mkdir()
            (rd / "summary.json").write_text(
                json.dumps({"executionCompleted": True, "deliverableReady": True, "routeCheck": "VERIFIED"}),
                encoding="utf-8",
            )
            (rd / "answer.txt").write_text("报告 ✅ → 无异常 • ≠\n第二行\n", encoding="utf-8")
            (rd / "events.ndjson").write_text(
                json.dumps({"type": "tool_call", "callId": "1", "tool": "read", "input": {"path": "x.py"}}) + "\n",
                encoding="utf-8",
            )
            (rd / "stderr.log").write_text("", encoding="utf-8")
            self.assertEqual(w.main(["pull", "--run-dir", str(rd), "--meta"]), 0)
            self.assertEqual(w.main(["pull", "--run-dir", str(rd), "--max-chars", "5"]), 0)
            self.assertEqual(w.main(["pull", "--run-dir", str(rd), "--full"]), 0)
            self.assertEqual(w.main(["pull", "--run-dir", str(rd), "--events-digest"]), 0)

    def test_pull_missing_is_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(w.main(["pull", "--run-dir", str(Path(tmp) / "missing")]), 1)


class BaselineExcludeTests(unittest.TestCase):
    def test_exclude_caches_and_exclude_dir_persist_across_capture_and_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "repo"
            target.mkdir()
            (target / "app.py").write_text("x = 1\n", encoding="utf-8")
            (target / "__pycache__").mkdir()
            (target / "__pycache__" / "app.cpython-312.pyc").write_bytes(b"\x00\x01")
            (target / "node_modules" / "pkg").mkdir(parents=True)
            (target / "node_modules" / "pkg" / "index.js").write_text("module.exports={}", encoding="utf-8")

            snap = Path(tmp) / "snap.json"
            rc = bl.main([
                "capture",
                str(target),
                str(snap),
                "--exclude-caches",
                "--exclude-dir",
                "node_modules",
            ])
            self.assertEqual(rc, 0)

            # Mutating cache/pytest/node_modules during a read-only test run must NOT trigger baseline diff
            (target / "__pycache__" / "app.cpython-312.pyc").write_bytes(b"\x99\x99")
            (target / ".pytest_cache").mkdir()
            (target / ".pytest_cache" / "README.md").write_text("pytest", encoding="utf-8")
            (target / "node_modules" / "pkg" / "extra.js").write_text("1", encoding="utf-8")
            self.assertEqual(bl.main(["check", str(target), str(snap)]), 0)

            # Mutating real tracked source file MUST trigger exit code 1
            (target / "app.py").write_text("x = 2\n", encoding="utf-8")
            self.assertEqual(bl.main(["check", str(target), str(snap)]), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)

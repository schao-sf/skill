#!/usr/bin/env python3
"""Standard-library bridge & baseline tests. Run: python -X utf8 -B scripts/run_bridge_tests.py"""
from __future__ import annotations

import contextlib
import http.server
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import baseline as bl
import dsh_worker as w


def _capture_main(fn, argv: list[str]) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = fn(argv)
    return rc, out.getvalue(), err.getvalue()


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
                "usage": {"inputTokens": 30, "outputTokens": 10, "cacheReadTokens": 100, "cacheWriteTokens": 20, "totalTokens": 160},
            },
            {"type": "final", "sessionId": "session-x", "reason": {"kind": "completed"}, "text": "ok ✅"},
        ]
        raw_lines = [json.dumps(r, ensure_ascii=False) for r in rows]
        got = w.scan_events(raw_lines)
        self.assertEqual(got["sessionId"], "session-x")
        self.assertEqual(got["cwd"], "C:/x")
        self.assertEqual(got["turns"], 1)
        self.assertEqual(got["steps"], 2)
        self.assertEqual(got["phase"], "finished")
        self.assertEqual(got["tools"], ["write"])
        self.assertEqual(got["lastTool"], "write")
        self.assertEqual(got["recentTools"], [{"tool": "write", "hint": "a.txt"}])
        self.assertEqual(got["toolCallCount"], 1)
        self.assertEqual(got["toolErrorCount"], 1)
        self.assertEqual(got["toolErrorCodes"], ["FS_SANDBOX_DENIED"])
        self.assertEqual(got["usage"]["totalTokens"], 330)
        self.assertEqual(got["usage"]["inputTokens"], 130)
        # Single-step context pressure comes from the latest step_end (30 + 100 + 20 = 150)
        self.assertEqual(got["lastContextTokens"], 150)
        self.assertEqual(got["reason"], "completed")
        self.assertIsNone(got["reasonHint"])
        self.assertEqual(got["text"], "ok ✅")
        self.assertTrue(got["finalTextNonEmpty"])
        self.assertEqual(got["malformedLines"], 0)

        digest = w.digest_events(raw_lines)
        dumped = json.dumps(digest, ensure_ascii=False)
        self.assertNotIn("SECRET", dumped)
        self.assertIn("FS_SANDBOX_DENIED", dumped)
        self.assertIn("file_path", dumped)
        self.assertIn("a.txt", dumped)

    def test_no_final_and_error(self):
        got = w.scan_events(["not json", json.dumps({"type": "error", "message": "boom"})])
        self.assertFalse(got["hasFinal"])
        self.assertEqual(got["malformedLines"], 1)
        self.assertEqual(got["error"], "boom")
        self.assertIsNone(got["usage"])
        self.assertIsNone(got["lastContextTokens"])

    def test_error_reason_and_max_tokens_classification(self):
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
        self.assertIn("events digest", got["reasonHint"])

        mt = w.scan_events([json.dumps({"type": "final", "reason": {"kind": "max-tokens"}, "text": "partial"})])
        self.assertEqual(mt["reason"], "max-tokens")
        self.assertIn("micro-tasks", mt["reasonHint"])

        blk = w.scan_events([json.dumps({"type": "final", "reason": {"kind": "blocked"}, "text": ""})])
        self.assertEqual(blk["reason"], "blocked")
        self.assertIn("permission mode", blk["reasonHint"])

    def test_empty_final_text_is_flagged(self):
        got = w.scan_events([json.dumps({"type": "final", "reason": {"kind": "completed"}, "text": ""})])
        self.assertTrue(got["hasFinal"])
        self.assertEqual(got["reason"], "completed")
        self.assertFalse(got["finalTextNonEmpty"])

    def test_tool_result_completed_is_not_execution_completion(self):
        got = w.scan_events([json.dumps({"type": "tool_result", "callId": "c", "status": "completed"})])
        self.assertFalse(got["hasFinal"])


class ToolHintAndTrailTests(unittest.TestCase):
    def test_extract_tool_hint_whitelisted_and_secret_free(self):
        self.assertEqual(
            w.extract_tool_hint("read", {"file_path": "C:/repo/src/deep/worker.py", "content": "SECRET_KEY=123"}),
            "worker.py",
        )
        self.assertEqual(
            w.extract_tool_hint("pwsh", {"command": "python -m unittest test_all.py --verbose", "path": "C:/repo"}),
            "python -m unittest",
        )
        self.assertIsNone(w.extract_tool_hint("custom", {"secret": "supersecret", "body": "huge"}))

    def test_format_tool_trail_collapses_consecutive_duplicates(self):
        trail = w.format_tool_trail([
            {"tool": "read", "hint": "a.py"},
            {"tool": "edit", "hint": "a.py"},
            {"tool": "pwsh", "hint": "python -m unittest"},
            {"tool": "pwsh", "hint": "python -m unittest"},
            {"tool": "pwsh", "hint": "python -m unittest"},
        ])
        self.assertEqual(trail, "read(a.py) -> edit(a.py) -> pwsh(python -m unittest) x3")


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

    def test_since_ms_isolates_current_turn_and_verify_cli(self):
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
                    "data": {"header": {"config": {"provider": "deepseek-official", "model": "deepseek-v4.1-flash", "reasoningEffort": "max", "contextWindow": 1048576}}},
                },
                {
                    "type": "request/header",
                    "seq": 2,
                    "time": 2200,
                    "data": {"header": {"config": {"provider": "deepseek-official", "model": "deepseek-v4.1-flash", "reasoningEffort": "low"}}},
                },
            ]
            (sdir / "session.v4.jsonl").write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")

            act_t2 = w.actual_route(home, sid, since_ms=2000)
            self.assertIsNotNone(act_t2)
            self.assertEqual(
                w.route_check(act_t2, {"provider": "deepseek-official", "model": "deepseek-v4.1-flash", "reasoning_effort": "low"}),
                "VERIFIED",
            )
            act_t3 = w.actual_route(home, sid, since_ms=3000)
            self.assertIsNone(act_t3)
            self.assertEqual(w.route_check(act_t3), "UNVERIFIED")

            # Test verify CLI command
            rc, out, _ = _capture_main(w.main, [
                "verify", "--dsh-home", str(home), "--session", sid, "--since-ms", "2000", "--effort", "low",
            ])
            self.assertEqual(rc, 0)
            self.assertTrue(out.startswith("verified "))
            rc2, out2, _ = _capture_main(w.main, [
                "verify", "--dsh-home", str(home), "--session", sid, "--since-ms", "2000", "--effort", "max", "--json",
            ])
            self.assertEqual(rc2, 1)
            self.assertEqual(json.loads(out2)["routeCheck"], "MISMATCH")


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


class ParsePrepLockAndStatusTests(unittest.TestCase):
    def test_parser_defaults_and_aliases(self):
        a = w._parser().parse_args(["run", "--cwd", "x", "--task-file", "t", "--run-dir", "r"])
        self.assertEqual(a.backend, "headless")
        self.assertEqual(a.permission_mode, "workspace-write")
        self.assertEqual(a.deepseek_api_key_env, "DEEPSEEK_API_KEY")
        self.assertEqual(a.effort, "max")
        self.assertEqual(a.timeout_sec, 900)
        self.assertIsNone(a.session)
        b = w._parser().parse_args(["run", "--backend", "inbox", "--remote", "box:/srv/app", "--task-file", "t", "--run-dir", "r", "--compact", "--session", "s1"])
        self.assertEqual(b.backend, "inbox")
        self.assertEqual(b.remote, "box:/srv/app")
        self.assertTrue(b.compact)

    def test_bom_stripped_and_prompt_wrapper_applied(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp) / "task.md"
            t.write_bytes("\ufeff# Task\nHello".encode("utf-8"))
            rd1 = Path(tmp) / "r1"
            a1 = w._parser().parse_args(["run", "--backend", "inbox", "--cwd", tmp, "--task-file", str(t), "--run-dir", str(rd1)])
            prep1 = w._prepare(a1)
            task1 = prep1[8]
            self.assertFalse(task1.startswith("\ufeff"))
            self.assertTrue(task1.startswith("# Task"))
            self.assertIn("[supervisor-runtime-rules]", task1)
            self.assertIn("wslpath", task1)

            rd2 = Path(tmp) / "r2"
            a2 = w._parser().parse_args(["run", "--backend", "inbox", "--cwd", tmp, "--task-file", str(t), "--run-dir", str(rd2), "--no-wrap"])
            prep2 = w._prepare(a2)
            self.assertEqual(prep2[8], "# Task\nHello")

    def test_session_mutex_lock_rejects_active_and_reclaims_stale(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            rd = home / "run-1"
            lock = w._acquire_session_lock(home, "session-abc", rd)
            try:
                # Current process PID is alive -> must refuse
                with self.assertRaises(w.SessionBusyError):
                    w._acquire_session_lock(home, "session-abc", home / "run-2")
            finally:
                w._release_session_lock(lock, expected_pid=os.getpid())
            self.assertFalse(lock.exists())

            # Write stale lock with impossible dead PID -> must auto-reclaim
            lock.parent.mkdir(parents=True, exist_ok=True)
            lock.write_text(json.dumps({"sessionId": "session-abc", "pid": 99999999, "runDir": "old"}), encoding="utf-8")
            reclaimed = w._acquire_session_lock(home, "session-abc", rd)
            self.assertTrue(reclaimed.exists())
            w._release_session_lock(reclaimed, expected_pid=os.getpid())

    def test_live_status_probe_and_compact_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            rd = Path(tmp) / "run-live"
            rd.mkdir()
            (rd / "process.json").write_text(
                json.dumps({"backend": "headless", "pid": os.getpid(), "startedMs": int(w.time.time() * 1000) - 5000, "state": "running"}),
                encoding="utf-8",
            )
            ev_lines = [
                json.dumps({"type": "session", "sessionId": "session-live", "cwd": tmp}),
                json.dumps({"type": "status", "phase": "step_start", "turn": 1, "step": 1}),
                json.dumps({"type": "tool_call", "callId": "1", "tool": "pwsh", "input": {"command": "pytest -q"}}),
                json.dumps({"type": "tool_call", "callId": "2", "tool": "pwsh", "input": {"command": "pytest -q"}}),
                '{"truncated_partial_line": ',
            ]
            (rd / "events.ndjson").write_text("\n".join(ev_lines), encoding="utf-8")

            rc, out, _ = _capture_main(w.main, ["status", "--run-dir", str(rd)])
            self.assertEqual(rc, 0)
            self.assertTrue(out.startswith("running "))
            self.assertIn("alive=true", out)
            self.assertIn("pwsh(pytest -q) x2", out)

            rc_j, out_j, _ = _capture_main(w.main, ["status", "--run-dir", str(rd), "--json"])
            self.assertEqual(rc_j, 0)
            self.assertEqual(out_j.count("\n"), 1)
            doc = json.loads(out_j)
            self.assertEqual(doc["stage"], "running")
            self.assertEqual(doc["toolCallCount"], 2)

    def test_format_run_compact_surfaces_stage_ctx_and_polluted_warning(self):
        summary = {
            "backend": "headless",
            "sessionId": "session-9",
            "durationMs": 12000,
            "routeCheck": "VERIFIED",
            "actualRoute": {"observations": [{"provider": "deepseek-official", "model": "deepseek-v4.1-flash", "reasoningEffort": "max"}]},
            "executionCompleted": False,
            "deliverableReady": False,
            "timedOut": True,
            "toolCallCount": 0,
            "lastContextTokens": 45000,
            "contextWindow": 1048576,
            "contextRatio": 0.043,
            "reason": "timeout",
            "reasonHint": w.classify_reason_hint("timeout"),
            "sessionPolluted": True,
        }
        txt = w.format_run_compact(summary, "", include_answer=True)
        self.assertTrue(txt.startswith("timeout "))
        self.assertIn("ctx=45k(4%)", txt)
        self.assertIn("session_polluted", txt)

    def test_base_url_and_desktop_route_parsing(self):
        self.assertEqual(w._validate_base_url("https://api.example.com/v1"), "https://api.example.com/v1")
        for bad in ["ftp://x", "https://u:p@x/v1", "https://x/v1?q=1", "https://x/v1#frag", "https:///v1"]:
            with self.assertRaises(ValueError):
                w._validate_base_url(bad)

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / "profiles" / "desktop").mkdir(parents=True)
            (home / "profiles" / "desktop" / "cordis.patch.yml").write_text(
                '- id: llm-deepseek\n  config:\n    baseURL: "https://gateway.example.com/v1"\n'
                '    models:\n      - id: deepseek-v4.1-flash\n        contextWindow: 1048576\n'
                '- id: agent-default-model\n  config:\n    provider: openrouter\n    model: ~z-ai/glm-latest:free\n    reasoningEffort: max\n',
                encoding="utf-8",
            )
            self.assertEqual(w._configured_base_url(home), "https://gateway.example.com/v1")
            self.assertEqual(w._configured_context_window(home, "deepseek-v4.1-flash"), 1048576)
            dr = w._configured_desktop_default_route(home)
            self.assertEqual(dr["provider"], "openrouter")
            self.assertEqual(dr["model"], "~z-ai/glm-latest:free")

    def test_probe_inbox_loopback_status(self):
        token = "test-secret-token-123"

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/v1/status" and self.headers.get("Authorization") == f"Bearer {token}":
                    body = json.dumps({"listening": True, "runningIds": ["t1"], "queuedIds": []}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(401)
                    self.end_headers()

            def log_message(self, *args):
                pass

        srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                ep = Path(tmp) / "server.json"
                ep.write_text(json.dumps({"version": 1, "url": f"http://127.0.0.1:{port}", "token": token}), encoding="utf-8")
                probe = w._probe_inbox(ep)
                self.assertTrue(probe["reachable"])
                self.assertEqual(probe["runningCount"], 1)
                self.assertNotIn(token, json.dumps(probe))
        finally:
            srv.shutdown()
            srv.server_close()

    def test_existing_run_dir_is_not_reused(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp) / "task.txt"
            t.write_text("do it", encoding="utf-8")
            run_dir = Path(tmp) / "existing"
            run_dir.mkdir()
            a = w._parser().parse_args(["run", "--cwd", tmp, "--task-file", str(t), "--run-dir", str(run_dir)])
            with self.assertRaises(ValueError):
                w._prepare(a)
            rc, _, _ = _capture_main(w.main, ["run", "--cwd", tmp, "--task-file", str(t), "--run-dir", str(run_dir)])
            self.assertEqual(rc, 1)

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

    def test_pull_meta_answer_and_events_digest_with_unicode(self):
        with tempfile.TemporaryDirectory() as tmp:
            rd = Path(tmp) / "run"
            rd.mkdir()
            (rd / "summary.json").write_text(
                json.dumps({"executionCompleted": True, "deliverableReady": True, "routeCheck": "VERIFIED", "durationMs": 3000}),
                encoding="utf-8",
            )
            (rd / "answer.txt").write_text("报告 ✅ → 无异常 • ≠\n第二行\n", encoding="utf-8")
            (rd / "events.ndjson").write_text(
                json.dumps({"type": "tool_call", "callId": "1", "tool": "read", "input": {"path": "x.py"}}) + "\n",
                encoding="utf-8",
            )
            (rd / "stderr.log").write_text("", encoding="utf-8")
            rc1, out1, _ = _capture_main(w.main, ["pull", "--run-dir", str(rd), "--meta"])
            self.assertEqual(rc1, 0)
            self.assertTrue(out1.startswith("done "))
            rc2, out2, _ = _capture_main(w.main, ["pull", "--run-dir", str(rd), "--meta", "--json"])
            self.assertEqual(rc2, 0)
            self.assertEqual(out2.count("\n"), 1)
            self.assertEqual(_capture_main(w.main, ["pull", "--run-dir", str(rd), "--max-chars", "5"])[0], 0)
            self.assertEqual(_capture_main(w.main, ["pull", "--run-dir", str(rd), "--full"])[0], 0)
            rc3, out3, _ = _capture_main(w.main, ["pull", "--run-dir", str(rd), "--events-digest"])
            self.assertEqual(rc3, 0)
            self.assertIn("read(x.py)", out3)

    def test_pull_missing_is_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            rc, _, _ = _capture_main(w.main, ["pull", "--run-dir", str(Path(tmp) / "missing")])
            self.assertEqual(rc, 1)

    def test_inbox_passthrough_forwards_flags_verbatim(self):
        if not w.BUNDLED_INBOX_SCRIPT.is_file() or not w._detect_node()[0]:
            self.skipTest("node or bundled dsh-inbox.mjs unavailable")
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", "-B", str(SCRIPT_DIR / "dsh_worker.py"), "inbox", "--help"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        self.assertEqual(proc.returncode, 0)
        self.assertIn("Usage: node dsh-inbox.mjs", proc.stdout.decode("utf-8", "replace"))


class BaselineExcludeAndCompactTests(unittest.TestCase):
    def test_exclude_caches_and_compact_output_stage_tokens(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "repo"
            target.mkdir()
            (target / "app.py").write_text("x = 1\n", encoding="utf-8")
            (target / "__pycache__").mkdir()
            (target / "__pycache__" / "app.cpython-312.pyc").write_bytes(b"\x00\x01")
            (target / "node_modules" / "pkg").mkdir(parents=True)
            (target / "node_modules" / "pkg" / "index.js").write_text("module.exports={}", encoding="utf-8")

            snap = Path(tmp) / "snap.json"
            rc, out, _ = _capture_main(bl.main, [
                "capture", str(target), str(snap), "--exclude-caches", "--exclude-dir", "node_modules", "--compact",
            ])
            self.assertEqual(rc, 0)
            self.assertTrue(out.startswith("captured "))

            # Mutating cache/pytest/node_modules during a read-only test run must NOT trigger baseline diff
            (target / "__pycache__" / "app.cpython-312.pyc").write_bytes(b"\x99\x99")
            (target / ".pytest_cache").mkdir()
            (target / ".pytest_cache" / "README.md").write_text("pytest", encoding="utf-8")
            (target / "node_modules" / "pkg" / "extra.js").write_text("1", encoding="utf-8")
            rc_c, out_c, _ = _capture_main(bl.main, ["check", str(target), str(snap), "--compact"])
            self.assertEqual(rc_c, 0)
            self.assertTrue(out_c.startswith("clean"))

            # Mutating real tracked source file MUST trigger exit code 1 + "changed"
            (target / "app.py").write_text("x = 2\n", encoding="utf-8")
            rc_m, out_m, _ = _capture_main(bl.main, ["check", str(target), str(snap), "--compact"])
            self.assertEqual(rc_m, 1)
            self.assertTrue(out_m.startswith("changed "))
            self.assertIn("M app.py", out_m)

            # Error case under --compact outputs "error " with exit code 2
            rc_e, out_e, _ = _capture_main(bl.main, ["check", str(target), str(Path(tmp) / "missing.json"), "--compact"])
            self.assertEqual(rc_e, 2)
            self.assertTrue(out_e.startswith("error "))


if __name__ == "__main__":
    unittest.main(verbosity=2)

#!/usr/bin/env python3
"""Bridge from an Antigravity supervisor to a DSH headless Worker. Standard library only."""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

PROVIDER = "deepseek-official"
DEFAULT_MODEL = "deepseek-v4.1-flash"
DEFAULT_EFFORT = "max"
EFFORT_CHOICES = ("off", "low", "high", "max", "fast", "auto", "default", "strict")
TOKEN_FIELDS = ("inputTokens", "outputTokens", "cacheReadTokens", "cacheWriteTokens", "totalTokens")
MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
KNOWN_EXE = Path(os.environ.get("DSH_EXE", "")) if os.environ.get("DSH_EXE") else Path(r"C:\Program Files\DSH\DeepSeek Harness.exe")
KNOWN_CLI = Path(os.environ.get("DSH_INSTALL_DIR", "")) / "resources" / "app.asar" / "dsh" / "node_modules" / "@deepseek-ai" / "dsh" / "lib" / "bin.js" if os.environ.get("DSH_INSTALL_DIR") else Path(r"C:\Program Files\DSH\resources\app.asar\dsh\node_modules\@deepseek-ai\dsh\lib\bin.js")


def _configure_utf8_stdio() -> None:
    """Prevent Windows GBK pipe UnicodeEncodeError without breaking test StringIO."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure") and hasattr(stream, "encoding"):
            try:
                if (stream.encoding or "").lower().replace("-", "") != "utf8":
                    stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _err(message: str, code: int = 1) -> int:
    print(f"error: {message}", file=sys.stderr)
    return code


def _norm_dir(path: str | Path | None) -> str | None:
    if not path:
        return None
    text = str(path).strip()
    if not text:
        return None
    try:
        resolved = os.path.realpath(text)
    except OSError:
        resolved = text
    return os.path.normcase(os.path.normpath(resolved))


def dirs_match(reported_cwd: str | Path | None, expected_cwd: str | Path | None) -> bool:
    left = _norm_dir(reported_cwd)
    right = _norm_dir(expected_cwd)
    return bool(left and right and left == right)


def resolve_effort(effort: str, permission_mode: str = "workspace-write") -> str:
    """Map explicit tier aliases (`fast`/`auto`/`default`/`strict`) to DSH concrete efforts."""
    norm = (effort or DEFAULT_EFFORT).strip().lower()
    if norm in ("default", "strict"):
        return "max"
    if norm == "fast":
        return "low"
    if norm == "auto":
        return "high" if permission_mode == "read-only" else "max"
    if norm in ("off", "low", "high", "max"):
        return norm
    raise ValueError(f"unsupported effort: {effort}")


def _discover_exe(explicit: str | None) -> Path:
    choices = [explicit, os.environ.get("DSH_NODE_EXECUTABLE"), os.environ.get("DSH_EXE"), str(KNOWN_EXE)]
    for choice in choices:
        if choice and Path(choice).is_file():
            return Path(choice).resolve()
    raise ValueError("DSH executable not found; pass --dsh-exe (path to DeepSeek Harness.exe)")


def _discover_cli(explicit: str | None, exe: Path) -> Path:
    # A Windows process outside Electron cannot stat files inside app.asar, while
    # Electron (ELECTRON_RUN_AS_NODE=1) can load them. Keep an ASAR candidate as a
    # path string and prove it with the actual child startup instead of exists().
    choices = [
        explicit,
        os.environ.get("DSH_INSTALL_DIR"),
        str(KNOWN_CLI),
        str(exe.parent / "resources" / "app.asar" / "dsh" / "node_modules" / "@deepseek-ai" / "dsh"),
    ]
    seen = set()
    for choice in choices:
        if not choice:
            continue
        p = Path(choice)
        candidate = p if p.name == "bin.js" else (p / "lib" / "bin.js")
        key = str(candidate).casefold()
        if key in seen:
            continue
        seen.add(key)
        if candidate.is_file() or ".asar" in str(candidate).lower():
            return candidate
    raise ValueError("DSH CLI entry not found; pass --dsh-cli (its bin.js) or DSH_INSTALL_DIR (package directory)")


def _configured_base_url(home: Path) -> str:
    """Best-effort reuse of the existing DSH Desktop DeepSeek gateway URL.

    Reads only the baseURL scalar from the existing desktop profile patch; it
    never reads a credential value. Returns empty when absent or malformed, so
    an explicit --dsh-base-url / DSH_SUPERVISOR_BASE_URL remains authoritative.
    """
    patch = home / "profiles" / "desktop" / "cordis.patch.yml"
    try:
        lines = patch.read_text(encoding="utf-8").splitlines()
    except OSError:
        return ""
    inside = False
    candidate = ""
    for line in lines:
        if line.startswith("- id:"):
            inside = (
                line.strip() in ("- id: llm-deepseek", '- id: "llm-deepseek"')
                or line.strip().startswith("- id: llm-deepseek ")
            )
            continue
        if inside:
            match = re.match(r"^\s{2,}baseURL:\s*(.*?)\s*$", line)
            if match:
                value = match.group(1)
                if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                    value = value[1:-1]
                candidate = value
                break
    if not candidate:
        return ""
    try:
        return _validate_base_url(candidate)
    except ValueError:
        return ""


def _validate_base_url(url: str) -> str:
    if not url:
        return ""
    parsed = urlsplit(url)
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.netloc
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("--dsh-base-url must be an HTTP(S) origin/path without credentials, query or fragment")
    return url


def _patch_text(base_url: str, *, credentials: bool, model: str = DEFAULT_MODEL, effort: str = DEFAULT_EFFORT) -> str:
    # Apply only to the child headless profile through --patch; never edit Desktop settings.
    lines = [
        "- id: agent-default-model",
        "  config:",
        "    provider: deepseek-official",
        "    model: " + json.dumps(model),
        "    reasoningEffort: " + effort,
        "- id: llm-deepseek",
        "  config:",
    ]
    if base_url:
        lines.append("    baseURL: " + json.dumps(base_url))
    lines += [
        "    reasoningEffort: " + effort,
        "    models:",
        "      - id: " + json.dumps(model),
        "        name: " + json.dumps(model),
        "        reasoningEfforts:",
        "          off: off",
        "          low: low",
        "          high: high",
        "          max: max",
    ]
    if credentials:
        lines += ["- id: credentials", "  disabled: false"]
    return "\n".join(lines) + "\n"


def _write_text(path: Path, text: str) -> None:
    if path.is_symlink():
        raise ValueError(f"refusing symlink output: {path}")
    path.write_text(text, encoding="utf-8", newline="\n")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def scan_events(lines: list[str]) -> dict:
    session = session_cwd = error_message = None
    tools: list[str] = []
    tool_call_count = 0
    tool_error_count = 0
    tool_error_codes: list[str] = []
    turns = 0
    steps = 0
    usage_totals = {k: 0 for k in TOKEN_FIELDS}
    has_usage = False
    final = None
    malformed = 0
    kinds: list[str] = []

    for raw in lines:
        raw = raw.strip()
        if not raw:
            continue
        try:
            event = json.loads(raw)
        except json.JSONDecodeError:
            malformed += 1
            continue
        if not isinstance(event, dict):
            malformed += 1
            continue
        kind = event.get("type")
        if isinstance(kind, str):
            kinds.append(kind)
        if kind == "session":
            session = event.get("sessionId")
            session_cwd = event.get("cwd")
        elif kind == "status":
            phase = event.get("phase")
            if phase == "turn_start":
                turns += 1
            elif phase == "step_start":
                steps += 1
            elif phase == "step_end":
                usage = event.get("usage")
                if isinstance(usage, dict):
                    for k in TOKEN_FIELDS:
                        val = usage.get(k)
                        if isinstance(val, (int, float)) and not isinstance(val, bool):
                            usage_totals[k] += int(val)
                            has_usage = True
        elif kind == "error":
            error_message = event.get("message")
        elif kind == "tool_call":
            tool_call_count += 1
            tool = event.get("tool") or event.get("name")
            if isinstance(tool, str):
                tools.append(tool)
        elif kind == "tool_result":
            if event.get("status") == "error":
                tool_error_count += 1
                err_obj = event.get("error")
                if isinstance(err_obj, dict):
                    code = err_obj.get("code") or err_obj.get("name")
                    if isinstance(code, str) and code and code not in tool_error_codes:
                        tool_error_codes.append(code)
        elif kind == "final":
            final = event

    reason = None
    if final is not None:
        r = final.get("reason")
        reason = r.get("kind") if isinstance(r, dict) else r
        if error_message is None and isinstance(r, dict):
            err = r.get("error")
            if isinstance(err, dict):
                error_message = err.get("message") or err.get("code")
            elif isinstance(err, str):
                error_message = err
    final_text = final.get("text") if isinstance(final, dict) else None
    return {
        "sessionId": session,
        "cwd": session_cwd,
        "eventCount": len(kinds),
        "turns": turns,
        "steps": steps,
        "tools": sorted(set(tools)),
        "toolCallCount": tool_call_count,
        "toolErrorCount": tool_error_count,
        "toolErrorCodes": tool_error_codes,
        "usage": usage_totals if has_usage else None,
        "hasFinal": final is not None,
        "reason": reason,
        "error": error_message,
        "malformedLines": malformed,
        "finalTextNonEmpty": bool(isinstance(final_text, str) and final_text.strip()),
        "text": final_text,
    }


def digest_events(lines: list[str], *, max_items: int = 80) -> list[dict]:
    """Build a content-free, secret-safe event digest for diagnosing Worker behavior."""
    items: list[dict] = []
    call_tools: dict[str, str] = {}
    for raw in lines:
        raw = raw.strip()
        if not raw:
            continue
        try:
            ev = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(ev, dict):
            continue
        kind = ev.get("type")
        if kind == "status" and ev.get("phase") in ("turn_start", "turn_end"):
            entry = {"type": "status", "phase": ev.get("phase"), "turn": ev.get("turn")}
            if ev.get("reason"):
                r = ev.get("reason")
                entry["reason"] = r.get("kind") if isinstance(r, dict) else r
            items.append(entry)
        elif kind == "tool_call":
            cid = str(ev.get("callId") or "")
            tool = str(ev.get("tool") or ev.get("name") or "unknown")
            if cid:
                call_tools[cid] = tool
            inp = ev.get("input")
            inp_keys = sorted(inp.keys()) if isinstance(inp, dict) else []
            items.append({"type": "tool_call", "callId": cid, "tool": tool, "inputKeys": inp_keys})
        elif kind == "tool_result":
            cid = str(ev.get("callId") or "")
            status = ev.get("status")
            entry = {"type": "tool_result", "callId": cid, "tool": call_tools.get(cid), "status": status}
            if status == "error":
                err_obj = ev.get("error")
                if isinstance(err_obj, dict):
                    entry["errorCode"] = err_obj.get("code")
                    entry["errorName"] = err_obj.get("name")
            items.append(entry)
        elif kind in ("error", "final"):
            r = ev.get("reason")
            items.append({
                "type": kind,
                "reason": r.get("kind") if isinstance(r, dict) else r,
                "hasText": bool(isinstance(ev.get("text"), str) and ev.get("text", "").strip()),
            })
    return items[-max_items:]


def _session_folders(dsh_home: Path, session_id: str | None) -> list[Path]:
    if not session_id or Path(session_id).name != session_id:
        return []
    root = dsh_home / "sessions"
    try:
        return [
            parent / session_id
            for parent in root.iterdir()
            if parent.is_dir() and (parent / session_id).is_dir()
        ]
    except OSError:
        return []


def _iter_log_events(path: Path):
    if path.name.endswith(".zstd"):
        import zstandard as zstd

        with path.open("rb") as raw:
            with zstd.ZstdDecompressor().stream_reader(raw, read_across_frames=True) as reader:
                data = reader.read().decode("utf-8", "replace")
    else:
        data = path.read_text(encoding="utf-8", errors="replace")
    for line in data.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            yield event


def _event_ms(event: dict) -> int | float | None:
    val = event.get("time")
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return val
    return None


def actual_route(dsh_home: Path, session_id: str | None, *, since_ms: int | None = None) -> dict | None:
    """Extract actual LLM routing headers from DSH v4 session logs.

    When `since_ms` is provided, only requests emitted during this attempt
    (`event.time >= since_ms`) are counted, preventing earlier turns in a
    continued `--session` from causing false MISMATCH or stale VERIFIED verdicts.
    """
    folders = _session_folders(dsh_home, session_id)
    observations = []
    paths = []
    for folder in folders:
        for name in ("session.v4.jsonl", "session.v4.jsonl.zstd"):
            path = folder / name
            if not path.is_file():
                continue
            try:
                for event in _iter_log_events(path):
                    if since_ms is not None:
                        ev_ms = _event_ms(event)
                        if ev_ms is None or ev_ms < since_ms:
                            continue
                    kind = event.get("type")
                    if kind == "model/selection":
                        data = event.get("data") or {}
                        observations.append({k: data.get(k) for k in ("provider", "model", "reasoningEffort")})
                    elif kind == "request/header":
                        data = event.get("data") or {}
                        header = data.get("header") or {}
                        config = header.get("config") or {}
                        if isinstance(config, dict):
                            observations.append({k: config.get(k) for k in ("provider", "model", "reasoningEffort")})
                if observations:
                    paths.append(str(path))
            except Exception:
                continue
            if observations:
                break
    if not observations:
        return None
    unique = []
    for row in observations:
        if row not in unique:
            unique.append(row)
    return {"observations": unique, "evidence": paths[0] if paths else None}


def route_check(actual: dict | None, requested: dict | None = None) -> str:
    """VERIFIED only when all observed requests in this run match the requested route."""
    rows = (actual or {}).get("observations") or []
    expected = requested or {"provider": PROVIDER, "model": DEFAULT_MODEL, "reasoning_effort": DEFAULT_EFFORT}
    if not rows:
        return "UNVERIFIED"
    expected_fields = {
        "provider": expected["provider"],
        "model": expected["model"],
        "reasoningEffort": expected["reasoning_effort"],
    }
    return "VERIFIED" if all(all(r.get(k) == v for k, v in expected_fields.items()) for r in rows) else "MISMATCH"


def build_argv(args: argparse.Namespace, *, exe: Path, cli: Path, patch: Path) -> list[str]:
    cmd = [
        str(exe),
        str(cli),
        "--profile",
        "headless",
        "--patch",
        str(patch),
        "--permission-mode",
        args.permission_mode,
        "--approval-policy",
        "never",
        "--json",
    ]
    if args.session:
        cmd += ["--session-id", args.session]
    return cmd + ["-"]


def _kill_process_tree(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        res = subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        return res.returncode == 0
    try:
        os.kill(pid, 9)
        return True
    except OSError:
        return False


def _prepare(args):
    cwd = Path(args.cwd).resolve()
    if not cwd.is_dir():
        raise ValueError("--cwd must be an existing directory")
    task_file = Path(args.task_file).resolve()
    task = task_file.read_text(encoding="utf-8")
    if not task.strip():
        raise ValueError("task file is empty")
    run_dir = Path(args.run_dir).resolve()
    if run_dir.exists():
        raise ValueError("--run-dir already exists; use a new directory")
    if args.timeout_sec is not None and args.timeout_sec < 0:
        raise ValueError("--timeout-sec must be >= 0 (0 disables timeout)")
    exe = _discover_exe(args.dsh_exe)
    cli = _discover_cli(args.dsh_cli, exe)
    home = Path(args.dsh_home or os.environ.get("DSH_HOME") or str(Path.home() / ".dsh")).resolve()
    base_url_source = "explicit"
    base_url = _validate_base_url(args.dsh_base_url or os.environ.get("DSH_SUPERVISOR_BASE_URL", ""))
    if not base_url:
        base_url = _configured_base_url(home)
        base_url_source = "desktop-config" if base_url else "provider-default"
    model = args.model
    if not MODEL_RE.fullmatch(model):
        raise ValueError("--model must be a simple routing id (letters, digits, . _ : -)")
    resolved_effort = resolve_effort(args.effort, args.permission_mode)
    requested = {"provider": PROVIDER, "model": model, "reasoning_effort": resolved_effort}
    run_dir.mkdir(parents=True)
    patch = run_dir / "worker.patch.yml"
    _write_text(
        patch,
        _patch_text(
            base_url,
            credentials=(home / ".credentials.yaml").is_file(),
            model=model,
            effort=resolved_effort,
        ),
    )
    env = os.environ.copy()
    env["ELECTRON_RUN_AS_NODE"] = "1"
    env["DSH_HOME"] = str(home)
    if base_url:
        env["DEEPSEEK_BASE_URL"] = base_url
    key_env = args.deepseek_api_key_env
    if key_env and os.environ.get(key_env):
        env["DEEPSEEK_API_KEY"] = os.environ[key_env]
    meta = {
        "created": _now(),
        "requestedRoute": requested,
        "effortInput": args.effort,
        "cwd": str(cwd),
        "permissionMode": args.permission_mode,
        "timeoutSec": args.timeout_sec,
        "taskFile": str(task_file),
        "session": args.session,
        "dshHome": str(home),
        "baseUrlSource": base_url_source,
        "baseUrlCustom": bool(base_url),
        "task": task,
    }
    _write_text(run_dir / "request.json", json.dumps(meta, ensure_ascii=False, indent=2) + "\n")
    return cwd, exe, cli, home, run_dir, patch, env, meta, task, args


def _execute(prep):
    cwd, exe, cli, home, run_dir, patch, env, meta, task, args = prep
    cmd = build_argv(args, exe=exe, cli=cli, patch=patch)
    event_file = run_dir / "events.ndjson"
    err_file = run_dir / "stderr.log"
    started_ms = int(time.time() * 1000) - 50
    t0 = time.monotonic()
    timed_out = False
    interrupted = False
    timeout_val = args.timeout_sec if (args.timeout_sec and args.timeout_sec > 0) else None

    proc = None
    with event_file.open("wb") as out, err_file.open("wb") as err:
        proc = subprocess.Popen(cmd, cwd=str(cwd), env=env, stdin=subprocess.PIPE, stdout=out, stderr=err)
        _write_text(
            run_dir / "process.json",
            json.dumps({"pid": proc.pid, "started": _now(), "startedMs": started_ms, "state": "running"}) + "\n",
        )
        try:
            proc.communicate(input=(task + "\n").encode("utf-8"), timeout=timeout_val)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_process_tree(proc.pid)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        except KeyboardInterrupt:
            interrupted = True
            _kill_process_tree(proc.pid)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass

    duration_ms = int(round((time.monotonic() - t0) * 1000))
    exit_code = proc.returncode if proc is not None else -1
    _write_text(
        run_dir / "process.json",
        json.dumps({
            "pid": proc.pid if proc else None,
            "startedMs": started_ms,
            "finished": _now(),
            "durationMs": duration_ms,
            "exitCode": exit_code,
            "timedOut": timed_out,
            "interrupted": interrupted,
            "state": "timed_out" if timed_out else ("interrupted" if interrupted else "finished"),
        })
        + "\n",
    )

    lines = event_file.read_text(encoding="utf-8", errors="replace").splitlines() if event_file.is_file() else []
    summary = scan_events(lines)
    if timed_out:
        summary["reason"] = "timeout"
        summary["error"] = f"worker exceeded --timeout-sec ({timeout_val}s) and process tree was terminated"
    elif interrupted:
        summary["reason"] = "interrupted"
        summary["error"] = "bridge interrupted; child process tree was terminated"

    summary.update({
        "exitCode": exit_code,
        "created": meta["created"],
        "durationMs": duration_ms,
        "timedOut": timed_out,
        "interrupted": interrupted,
        "cwdMatches": dirs_match(summary.get("cwd"), cwd),
    })
    actual = actual_route(home, summary.get("sessionId"), since_ms=started_ms)
    summary["actualRoute"] = actual
    summary["routeCheck"] = route_check(actual, meta["requestedRoute"])
    ok = (
        not timed_out
        and not interrupted
        and exit_code == 0
        and summary.get("hasFinal")
        and summary.get("reason") == "completed"
        and summary.get("cwdMatches") is True
        and summary["routeCheck"] == "VERIFIED"
    )
    summary["executionCompleted"] = bool(ok)
    summary["deliverableReady"] = bool(ok and summary.get("finalTextNonEmpty"))
    text = summary.pop("text", None) or ""
    _write_text(run_dir / "answer.txt", text)
    _write_text(run_dir / "summary.json", json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(summary, ensure_ascii=False))
    if interrupted:
        return 130
    return 0 if (ok and (summary.get("finalTextNonEmpty") or args.allow_empty_answer)) else 1


def command_run(args) -> int:
    try:
        return _execute(_prepare(args))
    except (ValueError, OSError) as exc:
        return _err(str(exc))


def command_pull(args) -> int:
    run_dir = Path(args.run_dir).resolve()
    try:
        if args.meta:
            summary = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
            print(json.dumps(summary, ensure_ascii=False))
            return 0
        if args.events_digest:
            ev_path = run_dir / "events.ndjson"
            err_path = run_dir / "stderr.log"
            lines = ev_path.read_text(encoding="utf-8", errors="replace").splitlines() if ev_path.is_file() else []
            stderr_tail = ""
            if err_path.is_file():
                stderr_tail = err_path.read_text(encoding="utf-8", errors="replace")[-500:].strip()
            payload = {"events": digest_events(lines, max_items=args.max_events), "stderrTail": stderr_tail}
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0
        text = (run_dir / "answer.txt").read_text(encoding="utf-8")
    except (OSError, ValueError) as exc:
        return _err(f"cannot read completed run: {exc}")
    if args.full:
        print(text, end="" if text.endswith("\n") else "\n")
    else:
        print(text[: args.max_chars])
    return 0


def command_doctor(args) -> int:
    home = Path(args.dsh_home or os.environ.get("DSH_HOME") or str(Path.home() / ".dsh")).resolve()
    exe_path = cli_path = None
    exe_err = cli_err = None
    try:
        exe = _discover_exe(args.dsh_exe)
        exe_path = str(exe)
        try:
            cli_path = str(_discover_cli(args.dsh_cli, exe))
        except ValueError as exc:
            cli_err = str(exc)
    except ValueError as exc:
        exe_err = str(exc)

    explicit_url = os.environ.get("DSH_SUPERVISOR_BASE_URL", "")
    desktop_url = _configured_base_url(home) if not explicit_url else ""
    base_url_source = "explicit" if explicit_url else ("desktop-config" if desktop_url else "provider-default")
    cred_store = (home / ".credentials.yaml").is_file()
    key_env = args.deepseek_api_key_env
    key_env_present = bool(key_env and os.environ.get(key_env))
    zstd_ok = importlib.util.find_spec("zstandard") is not None
    ready = bool(exe_path and cli_path and (cred_store or key_env_present))
    report = {
        "ok": ready,
        "python": sys.executable,
        "pythonVersion": sys.version.split()[0],
        "zstandardAvailable": zstd_ok,
        "dshExe": exe_path,
        "dshCli": cli_path,
        "dshHome": str(home),
        "credentialsStorePresent": cred_store,
        "apiKeyEnvName": key_env,
        "apiKeyEnvPresent": key_env_present,
        "baseUrlSource": base_url_source,
        "defaultRoute": {"provider": PROVIDER, "model": DEFAULT_MODEL, "reasoningEffort": DEFAULT_EFFORT},
        "errors": [e for e in (exe_err, cli_err) if e],
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if ready else 1


def command_cancel(args) -> int:
    run_dir = Path(args.run_dir).resolve()
    proc_file = run_dir / "process.json"
    sum_file = run_dir / "summary.json"
    if not proc_file.is_file():
        return _err(f"process.json not found in {run_dir}")
    info = json.loads(proc_file.read_text(encoding="utf-8"))
    if sum_file.is_file() or info.get("state") in ("finished", "timed_out", "interrupted", "cancelled"):
        print(json.dumps({"ok": True, "alreadyFinished": True, "pid": info.get("pid"), "state": info.get("state")}))
        return 0
    pid = int(info.get("pid") or 0)
    killed = _kill_process_tree(pid)
    info.update({"cancelled": _now(), "killedTree": killed, "state": "cancelled"})
    _write_text(proc_file, json.dumps(info) + "\n")
    print(json.dumps({"ok": killed, "alreadyFinished": False, "pid": pid, "killedTree": killed}))
    return 0 if killed else 1


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Antigravity supervisor -> DSH headless worker bridge")
    sub = p.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="run a task in DSH headless and wait for it")
    run.add_argument("--cwd", required=True, help="absolute workspace/project directory")
    run.add_argument("--task-file", required=True, help="UTF-8 task contract file")
    run.add_argument("--run-dir", required=True, help="new output directory for this attempt")
    run.add_argument("--session", help="exact DSH session id to continue after a finished run")
    run.add_argument(
        "--permission-mode",
        default="workspace-write",
        choices=("read-only", "workspace-write", "danger-full-access"),
    )
    run.add_argument("--timeout-sec", type=int, default=900, help="worker wall-clock timeout in seconds (0 disables)")
    run.add_argument("--allow-empty-answer", action="store_true", help="exit 0 even when final answer text is empty")
    run.add_argument("--dsh-home", help="DSH home (default: DSH_HOME or ~/.dsh)")
    run.add_argument("--dsh-exe", help="path to DeepSeek Harness.exe")
    run.add_argument("--dsh-cli", help="DSH package or bin.js path")
    run.add_argument("--dsh-base-url", default="", help="optional DSH-compatible Messages base URL")
    run.add_argument(
        "--deepseek-api-key-env",
        default="DEEPSEEK_API_KEY",
        help="env var NAME (not its value) for an API key if no DSH credential store is used",
    )
    run.add_argument("--model", default=DEFAULT_MODEL, help="DeepSeek model id (default: deepseek-v4.1-flash)")
    run.add_argument(
        "--effort",
        default=DEFAULT_EFFORT,
        choices=EFFORT_CHOICES,
        help="reasoning effort or explicit tier alias (default: max; aliases: fast->low, default/strict->max, auto)",
    )
    run.set_defaults(func=command_run)

    pull = sub.add_parser("pull", help="read a completed run result")
    pull.add_argument("--run-dir", required=True)
    pull.add_argument("--meta", action="store_true", help="show status JSON instead of answer")
    pull.add_argument("--events-digest", action="store_true", help="show content-free tool/error digest and stderr tail")
    pull.add_argument("--max-events", type=int, default=80, help="max events in --events-digest")
    pull.add_argument("--full", action="store_true", help="show full final answer")
    pull.add_argument("--max-chars", type=int, default=12000)
    pull.set_defaults(func=command_pull)

    doc = sub.add_parser("doctor", help="read-only preflight check for DSH exe, CLI, auth, gateway and zstandard")
    doc.add_argument("--dsh-home", help="DSH home (default: DSH_HOME or ~/.dsh)")
    doc.add_argument("--dsh-exe", help="path to DeepSeek Harness.exe")
    doc.add_argument("--dsh-cli", help="DSH package or bin.js path")
    doc.add_argument("--deepseek-api-key-env", default="DEEPSEEK_API_KEY")
    doc.set_defaults(func=command_doctor)

    can = sub.add_parser("cancel", help="terminate an active worker process tree recorded in process.json")
    can.add_argument("--run-dir", required=True)
    can.set_defaults(func=command_cancel)

    return p


def main(argv=None) -> int:
    _configure_utf8_stdio()
    args = _parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())

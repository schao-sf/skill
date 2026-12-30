#!/usr/bin/env python3
"""Bridge from an Antigravity supervisor to DSH Workers (headless CLI & dsh-task-inbox).

Standard library only (optional `zstandard` for compressed DSH v4 session logs).
"""
from __future__ import annotations

import argparse
import ctypes
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

PROVIDER = "deepseek-official"
DEFAULT_MODEL = "deepseek-v4.1-flash"
DEFAULT_EFFORT = "max"
EFFORT_CHOICES = ("off", "low", "high", "max", "fast", "auto", "default", "strict")
BACKEND_CHOICES = ("headless", "inbox")
TOKEN_FIELDS = ("inputTokens", "outputTokens", "cacheReadTokens", "cacheWriteTokens", "totalTokens")
MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/~-]{0,127}\Z")
SESSION_ID_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")
LOOPBACK_URL_RE = re.compile(r"^https?://(?:127\.0\.0\.1|localhost)(?::\d{1,5})?(?:/.*)?$", re.IGNORECASE)
KNOWN_EXE = Path(os.environ.get("DSH_EXE", "")) if os.environ.get("DSH_EXE") else Path(r"C:\Program Files\DSH\DeepSeek Harness.exe")
KNOWN_CLI = (Path(os.environ.get("DSH_INSTALL_DIR", "")) / "resources" / "app.asar" / "dsh" / "node_modules" / "@deepseek-ai" / "dsh" / "lib" / "bin.js") if os.environ.get("DSH_INSTALL_DIR") else Path(r"C:\Program Files\DSH\resources\app.asar\dsh\node_modules\@deepseek-ai\dsh\lib\bin.js")
BUNDLED_INBOX_SCRIPT = Path(__file__).resolve().parent / "dsh-inbox.mjs"

TOOL_HINT_MAX_CHARS = 40
RECENT_TOOLS_CAPACITY = 5
COMMAND_TOOL_RE = re.compile(r"bash|pwsh|powershell|shell|exec|command|terminal", re.IGNORECASE)
HINT_KEYS: tuple[tuple[str, str], ...] = (
    ("path", "path"),
    ("filePath", "path"),
    ("file_path", "path"),
    ("target", "path"),
    ("filename", "path"),
    ("file", "path"),
    ("command", "command"),
    ("cmd", "command"),
    ("pattern", "text"),
    ("query", "text"),
    ("glob", "text"),
    ("url", "text"),
)

PERMISSION_TO_INBOX_MODE = {
    "read-only": "read-only",
    "workspace-write": "edit",
    "danger-full-access": "full-access",
}

RUNTIME_WRAPPER_FOOTER = "\n".join([
    "",
    "---",
    "[supervisor-runtime-rules]",
    "- Sandbox/ACL fail-fast: If a command fails on a sandbox, ACL, or temp-directory permission error"
    " (e.g. WinError 5, EACCES, FS_SANDBOX_DENIED), try at most one minimal workaround (such as `python -B`);"
    " if still blocked, fail fast and report the exact blocker instead of running out-of-scope host diagnostics.",
    "- Windows/WSL paths: On Windows, if running under WSL `bash` and given a Windows path (`C:\\...`),"
    " convert it with `wslpath` or `/mnt/<drive>/...` before reading or writing.",
    "- Return contract: This task is reviewed automatically by an upstream Lead; end with a concise structured"
    " summary (changes, exact verification commands/exit codes, blockers/risks) instead of pasting raw logs.",
])


class SessionBusyError(ValueError):
    """Raised when another active supervisor worker holds the same session lock."""

    def __init__(self, session_id: str, pid: int, run_dir: str | None = None) -> None:
        detail = f"session {session_id!r} is already locked by active supervisor PID {pid}"
        if run_dir:
            detail += f" ({run_dir})"
        super().__init__(detail)
        self.session_id = session_id
        self.pid = pid
        self.run_dir = run_dir


def _configure_utf8_stdio() -> None:
    """Prevent Windows GBK pipe UnicodeEncodeError without breaking test StringIO."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure") and hasattr(stream, "encoding"):
            try:
                if (stream.encoding or "").lower().replace("-", "") != "utf8":
                    stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _emit_json(payload: dict) -> None:
    print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))


def _err(message: str, code: int = 1, *, as_json: bool = False, stage: str = "error") -> int:
    if as_json:
        _emit_json({"ok": False, "stage": stage, "error": message})
    else:
        print(f"{stage} err={_compact_inline(message, 300)}", file=sys.stderr)
    return code


def _compact_inline(value: object, max_chars: int = 200) -> str:
    if not isinstance(value, str):
        value = str(value)
    flat = re.sub(r"\s+", " ", value).strip()
    if len(flat) <= max_chars:
        return flat
    return flat[: max(1, max_chars - 1)] + "…"


def _format_tokens_short(n: int | float | None) -> str | None:
    if n is None or isinstance(n, bool):
        return None
    val = int(n)
    if val >= 1000:
        return f"{round(val / 1000)}k"
    return str(val)


def _compute_context_ratio(tokens: int | None, window: int | None) -> float | None:
    if tokens is None or window is None or window <= 0:
        return None
    return round(tokens / window, 3)


def _format_context(tokens: int | None, window: int | None = None, ratio: float | None = None) -> str | None:
    size = _format_tokens_short(tokens)
    if size is None:
        return None
    r = ratio if ratio is not None else _compute_context_ratio(tokens, window)
    if r is None:
        return size
    return f"{size}({round(r * 100)}%)"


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


def compose_worker_prompt(task: str, *, cwd: str | None = None, permission_mode: str = "workspace-write", wrap: bool = True) -> str:
    """Attach stable operational guardrails unless --no-wrap is requested."""
    body = task.strip()
    if not wrap:
        return body
    if "[supervisor-runtime-rules]" in body:
        return body
    return body + RUNTIME_WRAPPER_FOOTER


def extract_tool_hint(tool_name: str, raw_input: object) -> str | None:
    """Extract a content-free <=40-char target hint (basename / command prefix / pattern)."""
    parsed = raw_input
    if isinstance(raw_input, str):
        try:
            parsed = json.loads(raw_input)
        except ValueError:
            return None
    if not isinstance(parsed, dict):
        return None

    preferred = "command" if COMMAND_TOOL_RE.search(tool_name or "") else "path"
    ordered = [pair for pair in HINT_KEYS if pair[1] == preferred] + [pair for pair in HINT_KEYS if pair[1] != preferred]
    for key, kind in ordered:
        val = parsed.get(key)
        if not isinstance(val, str):
            continue
        cleaned = re.sub(r"\s+", " ", val).strip().strip("\"'")
        if not cleaned:
            continue
        if kind == "path":
            parts = [seg for seg in re.split(r"[\\/]+", cleaned) if seg]
            base = parts[-1] if parts else cleaned
            if len(base) <= TOOL_HINT_MAX_CHARS:
                return base
            return "…" + base[-(TOOL_HINT_MAX_CHARS - 1) :]
        if kind == "command":
            words = [w.strip("\"'") for w in cleaned.split(" ") if w.strip("\"'")][:3]
            if not words:
                continue
            head = " ".join(words)
            if len(head) <= TOOL_HINT_MAX_CHARS:
                return head
            return head[: TOOL_HINT_MAX_CHARS - 1] + "…"
        if len(cleaned) <= TOOL_HINT_MAX_CHARS:
            return cleaned
        return cleaned[: TOOL_HINT_MAX_CHARS - 1] + "…"
    return None


def format_tool_trail(recent_tools: list[dict]) -> str:
    """Render recent tool calls, collapsing consecutive identical calls to `xN`."""
    if not recent_tools:
        return ""
    runs: list[tuple[str, int]] = []
    for item in recent_tools:
        name = str(item.get("tool") or item.get("name") or "unknown")
        hint = item.get("hint")
        label = f"{name}({hint})" if hint else name
        if runs and runs[-1][0] == label:
            runs[-1] = (label, runs[-1][1] + 1)
        else:
            runs.append((label, 1))
    return " -> ".join(f"{label} x{count}" if count > 1 else label for label, count in runs)


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not handle:
                return False
            try:
                exit_code = ctypes.c_ulong(0)
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return False
                return exit_code.value == STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def _session_lock_path(home: Path, session_id: str) -> Path:
    safe = SESSION_ID_SAFE_RE.sub("_", session_id.strip()) or "session"
    return home / ".supervisor-locks" / f"{safe}.lock"


def _acquire_session_lock(home: Path, session_id: str, run_dir: Path) -> Path:
    lock_path = _session_lock_path(home, session_id)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({
        "sessionId": session_id,
        "pid": os.getpid(),
        "runDir": str(run_dir),
        "started": _now(),
    }, ensure_ascii=False).encode("utf-8")

    for _ in range(2):
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        try:
            fd = os.open(str(lock_path), flags, 0o600)
        except FileExistsError:
            try:
                existing = json.loads(lock_path.read_text(encoding="utf-8"))
                holder_pid = int(existing.get("pid") or 0)
                holder_run = existing.get("runDir")
            except Exception:
                holder_pid = 0
                holder_run = None
            if holder_pid and _is_pid_alive(holder_pid):
                raise SessionBusyError(session_id, holder_pid, holder_run)
            try:
                lock_path.unlink()
            except OSError:
                pass
            continue
        try:
            os.write(fd, payload)
        finally:
            os.close(fd)
        return lock_path
    raise SessionBusyError(session_id, 0)


def _release_session_lock(lock_path: Path | None, *, expected_pid: int | None = None) -> None:
    if lock_path is None or not lock_path.exists():
        return
    if expected_pid is not None:
        try:
            existing = json.loads(lock_path.read_text(encoding="utf-8"))
            if int(existing.get("pid") or 0) != expected_pid:
                return
        except Exception:
            pass
    try:
        lock_path.unlink()
    except OSError:
        pass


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


def _read_desktop_patch_lines(home: Path) -> list[str]:
    patch = home / "profiles" / "desktop" / "cordis.patch.yml"
    try:
        return patch.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []


def _configured_base_url(home: Path) -> str:
    """Best-effort reuse of the existing DSH Desktop DeepSeek gateway URL.

    Reads only the baseURL scalar from the existing desktop profile patch; it
    never reads a credential value. Returns empty when absent or malformed, so
    an explicit --dsh-base-url / DSH_SUPERVISOR_BASE_URL remains authoritative.
    """
    lines = _read_desktop_patch_lines(home)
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


def _configured_desktop_default_route(home: Path) -> dict | None:
    """Read DSH Desktop's agent-default-model (secret-free) for inbox route awareness."""
    lines = _read_desktop_patch_lines(home)
    inside = False
    found: dict[str, str] = {}
    for line in lines:
        if line.startswith("- id:"):
            inside = (
                line.strip() in ("- id: agent-default-model", '- id: "agent-default-model"')
                or line.strip().startswith("- id: agent-default-model ")
            )
            continue
        if inside:
            m = re.match(r"^\s{2,}(provider|model|reasoningEffort):\s*(.*?)\s*$", line)
            if m:
                key, val = m.group(1), m.group(2)
                if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
                    val = val[1:-1]
                found[key] = val
    return found if found else None


def _configured_context_window(home: Path, model: str | None) -> int | None:
    """Best-effort read of contextWindow for the target model from desktop patch."""
    if not model:
        return None
    lines = _read_desktop_patch_lines(home)
    in_deepseek = False
    matched_model = False
    for line in lines:
        if line.startswith("- id:"):
            in_deepseek = (
                line.strip() in ("- id: llm-deepseek", '- id: "llm-deepseek"')
                or line.strip().startswith("- id: llm-deepseek ")
            )
            matched_model = False
            continue
        if not in_deepseek:
            continue
        m_id = re.match(r"^\s+-\s+id:\s*(.*?)\s*$", line)
        if m_id:
            val = m_id.group(1).strip("\"'")
            matched_model = (val == model)
            continue
        if matched_model:
            m_cw = re.match(r"^\s+contextWindow:\s*(\d+)\s*$", line)
            if m_cw:
                return int(m_cw.group(1))
    return None


def _resolve_inbox_endpoint(home: Path, explicit: str | None = None) -> tuple[Path, str]:
    if explicit and explicit.strip():
        return Path(explicit.strip()).resolve(), "--inbox-endpoint"
    env_ep = os.environ.get("DSH_INBOX_ENDPOINT", "").strip()
    if env_ep:
        return Path(env_ep).resolve(), "DSH_INBOX_ENDPOINT"
    env_dir = os.environ.get("DSH_INBOX_DIR", "").strip()
    if env_dir:
        return (Path(env_dir) / "server.json").resolve(), "DSH_INBOX_DIR"
    return (home / "inbox" / "server.json").resolve(), "default"


def _probe_inbox(endpoint_path: Path, *, timeout_sec: float = 1.5) -> dict:
    """Non-mutating, secret-free liveness probe against dsh-task-inbox loopback server."""
    result: dict = {
        "endpointPath": str(endpoint_path),
        "endpointPresent": endpoint_path.is_file(),
        "reachable": False,
        "url": None,
        "runningCount": 0,
        "queuedCount": 0,
        "error": None,
    }
    if not endpoint_path.is_file():
        result["error"] = "server.json not found (install dsh-task-inbox in DSH Desktop and restart)"
        return result
    try:
        doc = json.loads(endpoint_path.read_text(encoding="utf-8-sig"))
    except Exception as exc:
        result["error"] = f"invalid server.json: {exc}"
        return result
    url = str(doc.get("url") or "").strip().rstrip("/")
    token = str(doc.get("token") or "").strip()
    if not url or not token or not LOOPBACK_URL_RE.match(url):
        result["error"] = "server.json missing valid loopback url or token"
        return result
    result["url"] = url
    req = urllib.request.Request(
        f"{url}/v1/status",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            if resp.status == 200:
                payload = json.loads(resp.read().decode("utf-8", "replace"))
                result["reachable"] = True
                result["runningCount"] = len(payload.get("runningIds") or [])
                result["queuedCount"] = len(payload.get("queuedIds") or [])
            else:
                result["error"] = f"HTTP {resp.status}"
    except urllib.error.HTTPError as exc:
        result["error"] = f"HTTP {exc.code}"
    except Exception as exc:
        result["error"] = str(exc)
    return result


def _detect_node() -> tuple[str | None, str | None]:
    node_bin = shutil.which("node")
    if not node_bin:
        return None, None
    try:
        proc = subprocess.run([node_bin, "-v"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=3, check=False)
        ver = proc.stdout.decode("utf-8", "replace").strip() if proc.returncode == 0 else None
        return node_bin, ver
    except Exception:
        return node_bin, None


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


def classify_reason_hint(reason: str | None) -> str | None:
    if reason is None or reason == "completed":
        return None
    if reason == "max-tokens":
        return "output token ceiling reached; split into smaller micro-tasks"
    if reason == "blocked":
        return "turn blocked before running; check permission mode or policy errors"
    if reason == "aborted":
        return "turn aborted before completion"
    if reason == "timeout":
        return "worker hit wall-clock timeout; inspect progress or split into smaller micro-tasks"
    if reason == "interrupted":
        return "bridge interrupted before completion"
    if reason == "error":
        return "provider or runtime error during turn; inspect error and events digest"
    return f"unrecognized terminal reason {reason!r}; inspect events digest before deciding"


def scan_events(lines: list[str]) -> dict:
    session = session_cwd = error_message = None
    tools: list[str] = []
    recent_tools: list[dict] = []
    last_tool: str | None = None
    tool_call_count = 0
    tool_error_count = 0
    tool_error_codes: list[str] = []
    turns = 0
    steps = 0
    usage_totals = {k: 0 for k in TOKEN_FIELDS}
    has_usage = False
    last_context_tokens: int | None = None
    phase = "starting"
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
            ev_phase = event.get("phase")
            if ev_phase == "turn_start":
                turns += 1
                phase = "waiting_api"
            elif ev_phase == "step_start":
                steps += 1
                phase = "waiting_api"
            elif ev_phase == "step_end":
                phase = "responding"
                usage = event.get("usage")
                if isinstance(usage, dict):
                    step_ctx = 0
                    has_step_ctx = False
                    for k in TOKEN_FIELDS:
                        val = usage.get(k)
                        if isinstance(val, (int, float)) and not isinstance(val, bool):
                            usage_totals[k] += int(val)
                            has_usage = True
                            if k in ("inputTokens", "cacheReadTokens", "cacheWriteTokens"):
                                step_ctx += int(val)
                                has_step_ctx = True
                    if has_step_ctx:
                        last_context_tokens = step_ctx
            elif ev_phase == "turn_end":
                phase = "finished"
        elif kind == "error":
            error_message = event.get("message")
        elif kind == "tool_call":
            tool_call_count += 1
            tool = event.get("tool") or event.get("name")
            tool_name = tool if isinstance(tool, str) else "unknown"
            if isinstance(tool, str):
                tools.append(tool)
            last_tool = tool_name
            phase = "tool_running"
            hint = extract_tool_hint(tool_name, event.get("input"))
            entry: dict[str, object] = {"tool": tool_name}
            if hint is not None:
                entry["hint"] = hint
            recent_tools.append(entry)
            if len(recent_tools) > RECENT_TOOLS_CAPACITY:
                recent_tools.pop(0)
        elif kind == "tool_result":
            phase = "waiting_api"
            if event.get("status") == "error":
                tool_error_count += 1
                err_obj = event.get("error")
                if isinstance(err_obj, dict):
                    code = err_obj.get("code") or err_obj.get("name")
                    if isinstance(code, str) and code and code not in tool_error_codes:
                        tool_error_codes.append(code)
        elif kind == "final":
            final = event
            phase = "finished"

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
        "phase": phase,
        "tools": sorted(set(tools)),
        "lastTool": last_tool,
        "recentTools": recent_tools,
        "toolCallCount": tool_call_count,
        "toolErrorCount": tool_error_count,
        "toolErrorCodes": tool_error_codes,
        "usage": usage_totals if has_usage else None,
        "lastContextTokens": last_context_tokens,
        "hasFinal": final is not None,
        "reason": reason,
        "reasonHint": classify_reason_hint(reason),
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
            entry: dict[str, object] = {"type": "status", "phase": ev.get("phase"), "turn": ev.get("turn")}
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
            hint = extract_tool_hint(tool, inp)
            item: dict[str, object] = {"type": "tool_call", "callId": cid, "tool": tool, "inputKeys": inp_keys}
            if hint is not None:
                item["hint"] = hint
            items.append(item)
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
    context_window: int | None = None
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
                        cw = data.get("contextWindow")
                        if isinstance(cw, int) and cw > 0:
                            context_window = cw
                    elif kind == "request/header":
                        data = event.get("data") or {}
                        header = data.get("header") or {}
                        config = header.get("config") or {}
                        if isinstance(config, dict):
                            observations.append({k: config.get(k) for k in ("provider", "model", "reasoningEffort")})
                            cw = config.get("contextWindow") or header.get("contextWindow")
                            if isinstance(cw, int) and cw > 0:
                                context_window = cw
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
    out: dict = {"observations": unique, "evidence": paths[0] if paths else None}
    if context_window is not None:
        out["contextWindow"] = context_window
    return out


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


def _stage_of_summary(summary: dict) -> str:
    if summary.get("timedOut"):
        return "timeout"
    if summary.get("interrupted"):
        return "interrupted"
    if summary.get("executionCompleted") and summary.get("deliverableReady"):
        return "done"
    if summary.get("executionCompleted") and not summary.get("deliverableReady"):
        return "empty_answer"
    if summary.get("routeCheck") == "MISMATCH":
        return "route_mismatch"
    return "error"


def _format_route_tag(summary: dict) -> str:
    check = summary.get("routeCheck") or "UNVERIFIED"
    obs = (summary.get("actualRoute") or {}).get("observations") or []
    if obs:
        first = obs[-1]
        model = first.get("model") or "?"
        eff = first.get("reasoningEffort") or "?"
        return f"{check}({model}/{eff})"
    return str(check)


def format_run_compact(summary: dict, answer_text: str, *, include_answer: bool = True, max_chars: int = 12000) -> str:
    stage = _stage_of_summary(summary)
    dur_s = int(round((summary.get("durationMs") or 0) / 1000))
    parts = [stage]
    backend = summary.get("backend")
    if backend:
        parts.append(f"backend={backend}")
    if summary.get("taskId"):
        parts.append(f"task={summary['taskId']}")
    if summary.get("sessionId"):
        parts.append(f"sid={summary['sessionId']}")
    parts.append(f"dur={dur_s}s")
    parts.append(f"route={_format_route_tag(summary)}")
    calls = summary.get("toolCallCount")
    if isinstance(calls, int) and calls > 0:
        parts.append(f"calls={calls}")
    steps = summary.get("steps")
    if isinstance(steps, int) and steps > 0:
        parts.append(f"steps={steps}")
    tool_errs = summary.get("toolErrorCount") or 0
    if tool_errs > 0:
        codes = ",".join(summary.get("toolErrorCodes") or [])
        parts.append(f"tool_errs={tool_errs}({codes})" if codes else f"tool_errs={tool_errs}")
    ctx = _format_context(
        summary.get("lastContextTokens"),
        summary.get("contextWindow"),
        summary.get("contextRatio"),
    )
    if ctx:
        parts.append(f"ctx={ctx}")
    usage = summary.get("usage")
    if isinstance(usage, dict):
        tot = _format_tokens_short(usage.get("totalTokens"))
        out = _format_tokens_short(usage.get("outputTokens"))
        if tot and out:
            parts.append(f"tok={tot}/{out}")
    if summary.get("compacted") is not None:
        parts.append(f"compacted={str(bool(summary['compacted'])).lower()}")
    if summary.get("reason") and summary.get("reason") != "completed":
        parts.append(f"reason={summary['reason']}")
    if summary.get("error"):
        parts.append(f"err={_compact_inline(summary['error'], 180)}")

    lines = [" ".join(parts)]
    trail = format_tool_trail(summary.get("recentTools") or [])
    if trail:
        lines.append(f"tools: {trail}")
    if summary.get("reasonHint"):
        lines.append(f"hint: {summary['reasonHint']}")
    if summary.get("sessionPolluted"):
        lines.append(
            "warning: session_polluted (0 tool calls); start a fresh session"
            " (or pass --compact on inbox backend) instead of reusing --session"
        )
    if include_answer and answer_text:
        lines.append("---")
        body = answer_text if max_chars <= 0 else answer_text[:max_chars]
        if max_chars > 0 and len(answer_text) > max_chars:
            body += f"\n…[+{len(answer_text) - max_chars} chars; use `pull --full`]"
        lines.append(body.rstrip("\n"))
    return "\n".join(lines)


def _prepare(args):
    backend = getattr(args, "backend", "headless") or "headless"
    remote = getattr(args, "remote", None)
    if backend == "headless" and remote:
        raise ValueError("--remote requires --backend inbox")
    if not args.cwd and not remote:
        raise ValueError("--cwd is required (or pass --remote with --backend inbox)")
    if args.cwd and remote:
        raise ValueError("--cwd and --remote are mutually exclusive")
    if getattr(args, "compact", False) and backend != "inbox":
        raise ValueError("--compact requires --backend inbox")
    if getattr(args, "compact", False) and not args.session:
        raise ValueError("--compact requires --session")

    cwd: Path | None = None
    if args.cwd:
        cwd = Path(args.cwd).resolve()
        if not cwd.is_dir():
            raise ValueError("--cwd must be an existing directory")
    task_file = Path(args.task_file).resolve()
    raw_task = task_file.read_text(encoding="utf-8-sig")
    if not raw_task.strip():
        raise ValueError("task file is empty")
    wrap = not getattr(args, "no_wrap", False)
    task = compose_worker_prompt(
        raw_task,
        cwd=str(cwd) if cwd else remote,
        permission_mode=args.permission_mode,
        wrap=wrap,
    )
    run_dir = Path(args.run_dir).resolve()
    if run_dir.exists():
        raise ValueError("--run-dir already exists; use a new directory")
    if args.timeout_sec is not None and args.timeout_sec < 0:
        raise ValueError("--timeout-sec must be >= 0 (0 disables timeout)")

    home = Path(args.dsh_home or os.environ.get("DSH_HOME") or str(Path.home() / ".dsh")).resolve()
    provider = getattr(args, "provider", PROVIDER) or PROVIDER
    model = args.model
    if not MODEL_RE.fullmatch(model):
        raise ValueError("--model must be a simple routing id (letters, digits, . _ : / ~ -)")
    resolved_effort = resolve_effort(args.effort, args.permission_mode)
    requested = {"provider": provider, "model": model, "reasoning_effort": resolved_effort}

    exe = cli = patch = env = None
    base_url = ""
    base_url_source = "desktop-inbox"
    if backend == "headless":
        if provider != PROVIDER:
            raise ValueError(f"headless backend only supports provider {PROVIDER!r}, got {provider!r}")
        exe = _discover_exe(args.dsh_exe)
        cli = _discover_cli(args.dsh_cli, exe)
        base_url_source = "explicit"
        base_url = _validate_base_url(args.dsh_base_url or os.environ.get("DSH_SUPERVISOR_BASE_URL", ""))
        if not base_url:
            base_url = _configured_base_url(home)
            base_url_source = "desktop-config" if base_url else "provider-default"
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
    else:
        run_dir.mkdir(parents=True)
        env = os.environ.copy()
        env["DSH_HOME"] = str(home)

    meta = {
        "created": _now(),
        "backend": backend,
        "requestedRoute": requested,
        "effortInput": args.effort,
        "cwd": str(cwd) if cwd else None,
        "remote": remote,
        "permissionMode": args.permission_mode,
        "timeoutSec": args.timeout_sec,
        "checkpointSec": getattr(args, "checkpoint", 300),
        "compact": bool(getattr(args, "compact", False)),
        "wrappedPrompt": wrap,
        "taskFile": str(task_file),
        "session": args.session,
        "dshHome": str(home),
        "baseUrlSource": base_url_source,
        "baseUrlCustom": bool(base_url),
        "task": raw_task,
    }
    _write_text(run_dir / "request.json", json.dumps(meta, ensure_ascii=False, indent=2) + "\n")
    return cwd, exe, cli, home, run_dir, patch, env, meta, task, args


def _execute_headless(prep) -> int:
    cwd, exe, cli, home, run_dir, patch, env, meta, task, args = prep
    lock_path: Path | None = None
    if args.session:
        lock_path = _acquire_session_lock(home, args.session, run_dir)

    try:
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
                json.dumps({
                    "backend": "headless",
                    "pid": proc.pid,
                    "bridgePid": os.getpid(),
                    "session": args.session,
                    "started": _now(),
                    "startedMs": started_ms,
                    "state": "running",
                }) + "\n",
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
                "backend": "headless",
                "pid": proc.pid if proc else None,
                "bridgePid": os.getpid(),
                "session": args.session,
                "startedMs": started_ms,
                "finished": _now(),
                "durationMs": duration_ms,
                "exitCode": exit_code,
                "timedOut": timed_out,
                "interrupted": interrupted,
                "state": "timed_out" if timed_out else ("interrupted" if interrupted else "finished"),
            }) + "\n",
        )

        lines = event_file.read_text(encoding="utf-8", errors="replace").splitlines() if event_file.is_file() else []
        summary = scan_events(lines)
        if timed_out:
            summary["reason"] = "timeout"
            summary["reasonHint"] = classify_reason_hint("timeout")
            summary["error"] = f"worker exceeded --timeout-sec ({timeout_val}s) and process tree was terminated"
        elif interrupted:
            summary["reason"] = "interrupted"
            summary["reasonHint"] = classify_reason_hint("interrupted")
            summary["error"] = "bridge interrupted; child process tree was terminated"

        summary.update({
            "backend": "headless",
            "exitCode": exit_code,
            "created": meta["created"],
            "startedMs": started_ms,
            "durationMs": duration_ms,
            "timedOut": timed_out,
            "interrupted": interrupted,
            "cwdMatches": dirs_match(summary.get("cwd"), cwd),
        })
        actual = actual_route(home, summary.get("sessionId"), since_ms=started_ms)
        summary["actualRoute"] = actual
        summary["routeCheck"] = route_check(actual, meta["requestedRoute"])
        cw = (actual or {}).get("contextWindow") or _configured_context_window(home, meta["requestedRoute"]["model"])
        if cw is not None:
            summary["contextWindow"] = cw
        ratio = _compute_context_ratio(summary.get("lastContextTokens"), cw)
        if ratio is not None:
            summary["contextRatio"] = ratio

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
        summary["sessionPolluted"] = bool(
            summary.get("sessionId")
            and summary.get("toolCallCount", 0) == 0
            and (timed_out or interrupted or not summary["deliverableReady"])
        )
        text = summary.pop("text", None) or ""
        _write_text(run_dir / "answer.txt", text)
        _write_text(run_dir / "summary.json", json.dumps(summary, ensure_ascii=False, indent=2) + "\n")

        if getattr(args, "json", False):
            _emit_json(summary)
        else:
            print(format_run_compact(
                summary,
                text,
                include_answer=not getattr(args, "no_answer", False),
                max_chars=getattr(args, "max_chars", 12000),
            ))
        if interrupted:
            return 130
        return 0 if (ok and (summary.get("finalTextNonEmpty") or args.allow_empty_answer)) else 1
    finally:
        _release_session_lock(lock_path, expected_pid=os.getpid())


def _execute_inbox(prep) -> int:
    cwd, _exe, _cli, home, run_dir, _patch, env, meta, task, args = prep
    node_bin, _ = _detect_node()
    if not node_bin:
        return _err("node executable not found; dsh-task-inbox backend requires Node.js >= 22", 2, as_json=args.json, stage="unreachable")
    if not BUNDLED_INBOX_SCRIPT.is_file():
        return _err(f"bundled dsh-inbox.mjs not found at {BUNDLED_INBOX_SCRIPT}", 2, as_json=args.json, stage="unreachable")

    task_body_file = run_dir / "inbox-body.txt"
    _write_text(task_body_file, task + "\n")
    inbox_mode = PERMISSION_TO_INBOX_MODE[args.permission_mode]
    checkpoint_sec = int(getattr(args, "checkpoint", 300) or 300)
    cmd = [
        node_bin,
        str(BUNDLED_INBOX_SCRIPT),
        "dispatch",
        "--mode",
        inbox_mode,
        "--checkpoint",
        str(checkpoint_sec),
        "--body-file",
        str(task_body_file),
        "--json",
    ]
    if getattr(args, "inbox_endpoint", None):
        cmd += ["--endpoint", args.inbox_endpoint]
    if cwd is not None:
        cmd += ["--cwd", str(cwd)]
    elif meta.get("remote"):
        cmd += ["--remote", str(meta["remote"])]
    if args.session:
        cmd += ["--session", args.session]
    if getattr(args, "compact", False):
        cmd.append("--compact")

    started_ms = int(time.time() * 1000) - 50
    t0 = time.monotonic()
    _write_text(
        run_dir / "process.json",
        json.dumps({
            "backend": "inbox",
            "bridgePid": os.getpid(),
            "session": args.session,
            "started": _now(),
            "startedMs": started_ms,
            "state": "running",
        }) + "\n",
    )
    proc = subprocess.run(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    duration_ms = int(round((time.monotonic() - t0) * 1000))
    raw_out = proc.stdout.decode("utf-8", "replace").strip()
    raw_err = proc.stderr.decode("utf-8", "replace").strip()
    _write_text(run_dir / "inbox-stdout.log", raw_out + ("\n" if raw_out else ""))
    _write_text(run_dir / "stderr.log", raw_err + ("\n" if raw_err else ""))

    payload: dict = {}
    if raw_out:
        try:
            parsed = json.loads(raw_out.splitlines()[-1])
            if isinstance(parsed, dict):
                payload = parsed
        except ValueError:
            payload = {}

    stage = str(payload.get("stage") or "")
    task_id = payload.get("taskId") or payload.get("task_id")

    # Interactive / non-terminal exits: 3 (checkpoint), 4 (approval), 5 (question)
    if proc.returncode in (3, 4, 5) or stage in ("checkpoint", "approval", "question"):
        state_name = stage or {3: "checkpoint", 4: "approval", 5: "question"}.get(proc.returncode, "running")
        _write_text(
            run_dir / "process.json",
            json.dumps({
                "backend": "inbox",
                "bridgePid": os.getpid(),
                "taskId": task_id,
                "session": (payload.get("progress") or {}).get("session_id") or args.session,
                "startedMs": started_ms,
                "updated": _now(),
                "durationMs": duration_ms,
                "state": state_name,
            }) + "\n",
        )
        _write_text(run_dir / f"{state_name}.json", json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        if args.json:
            _emit_json(payload)
        else:
            print(_format_inbox_pause(state_name, payload))
        return proc.returncode if proc.returncode in (3, 4, 5) else 3

    # Unreachable or CLI usage error (exit 2)
    if proc.returncode == 2 or stage == "unreachable":
        err_msg = payload.get("error") or raw_err or raw_out or "dsh-task-inbox server unreachable"
        _write_text(
            run_dir / "process.json",
            json.dumps({"backend": "inbox", "startedMs": started_ms, "finished": _now(), "durationMs": duration_ms, "state": "unreachable"}) + "\n",
        )
        return _err(str(err_msg), 2, as_json=args.json, stage="unreachable")

    # Terminal finished result (exit 0 or 1)
    result_obj = payload.get("result") if isinstance(payload.get("result"), dict) else payload
    session_id = result_obj.get("session_id") or payload.get("session_id")
    body = str(result_obj.get("body") or "")
    status_str = str(result_obj.get("status") or ("done" if proc.returncode == 0 else "error"))
    reported_cwd = result_obj.get("cwd")
    actual = actual_route(home, session_id, since_ms=started_ms)
    if getattr(args, "allow_desktop_route", False):
        rcheck = "VERIFIED" if actual else "UNVERIFIED"
    else:
        rcheck = route_check(actual, meta["requestedRoute"])

    cwd_ok = True if meta.get("remote") else dirs_match(reported_cwd, cwd)
    ctx_tokens = result_obj.get("context_tokens")
    ctx_window = result_obj.get("context_window") or (actual or {}).get("contextWindow")
    ctx_ratio = result_obj.get("context_ratio")
    if ctx_ratio is None:
        ctx_ratio = _compute_context_ratio(ctx_tokens, ctx_window)

    ok = (
        proc.returncode == 0
        and status_str == "done"
        and cwd_ok
        and rcheck == "VERIFIED"
    )
    summary = {
        "backend": "inbox",
        "taskId": task_id or result_obj.get("taskId"),
        "sessionId": session_id,
        "cwd": reported_cwd,
        "cwdMatches": cwd_ok,
        "exitCode": proc.returncode,
        "created": meta["created"],
        "startedMs": started_ms,
        "durationMs": duration_ms,
        "timedOut": False,
        "interrupted": False,
        "hasFinal": True,
        "reason": "completed" if status_str == "done" else "error",
        "reasonHint": classify_reason_hint("completed" if status_str == "done" else "error"),
        "error": result_obj.get("error") or payload.get("error"),
        "lastContextTokens": ctx_tokens,
        "contextWindow": ctx_window,
        "contextRatio": ctx_ratio,
        "compacted": result_obj.get("compacted"),
        "actualRoute": actual,
        "routeCheck": rcheck,
        "finalTextNonEmpty": bool(body.strip()),
        "executionCompleted": bool(ok),
        "deliverableReady": bool(ok and body.strip()),
        "sessionPolluted": bool(status_str != "done" and "0 tool calls" in body),
    }
    _write_text(
        run_dir / "process.json",
        json.dumps({
            "backend": "inbox",
            "taskId": summary["taskId"],
            "session": session_id,
            "startedMs": started_ms,
            "finished": _now(),
            "durationMs": duration_ms,
            "exitCode": proc.returncode,
            "state": "finished",
        }) + "\n",
    )
    _write_text(run_dir / "answer.txt", body)
    _write_text(run_dir / "summary.json", json.dumps(summary, ensure_ascii=False, indent=2) + "\n")

    if args.json:
        _emit_json(summary)
    else:
        print(format_run_compact(
            summary,
            body,
            include_answer=not getattr(args, "no_answer", False),
            max_chars=getattr(args, "max_chars", 12000),
        ))
    return 0 if (ok and (summary["finalTextNonEmpty"] or args.allow_empty_answer)) else 1


def _format_inbox_pause(stage: str, payload: dict) -> str:
    task_id = payload.get("taskId") or payload.get("task_id") or "?"
    prog = payload.get("progress") if isinstance(payload.get("progress"), dict) else {}
    lines: list[str] = []
    if stage == "checkpoint":
        head = [f"checkpoint backend=inbox task={task_id}"]
        if prog.get("session_id"):
            head.append(f"sid={prog['session_id']}")
        if prog.get("elapsed_sec") is not None:
            head.append(f"elapsed={prog['elapsed_sec']}s")
        if prog.get("phase"):
            head.append(f"phase={prog['phase']}")
        if prog.get("last_stream_chunk_sec_ago") is not None:
            head.append(f"chunk={prog['last_stream_chunk_sec_ago']}s")
        if prog.get("tool_calls") is not None:
            head.append(f"calls={prog['tool_calls']}")
        ctx = _format_context(prog.get("context_tokens"), prog.get("context_window"), prog.get("context_ratio"))
        if ctx:
            head.append(f"ctx={ctx}")
        lines.append(" ".join(head))
    elif stage == "approval":
        ap = payload.get("approval") if isinstance(payload.get("approval"), dict) else payload
        lines.append(f"approval backend=inbox id={ap.get('approvalId') or ap.get('id') or '?'} task={task_id} tool={ap.get('toolName') or '?'}")
        if ap.get("reason"):
            lines.append(f"reason: {_compact_inline(ap['reason'], 260)}")
        if ap.get("toolArguments"):
            lines.append(f"args: {_compact_inline(ap['toolArguments'], 300)}")
    elif stage == "question":
        q = payload.get("question") if isinstance(payload.get("question"), dict) else payload
        lines.append(f"question backend=inbox id={q.get('questionId') or q.get('id') or '?'} task={task_id}")
        for item in (q.get("questions") or [])[:5]:
            if isinstance(item, dict):
                opts = " | ".join(str(o.get("label") if isinstance(o, dict) else o) for o in (item.get("options") or []))
                lines.append(f"  [{item.get('id', '?')}] {_compact_inline(item.get('question', ''), 200)}" + (f": {opts}" if opts else ""))
    trail = format_tool_trail(prog.get("recent_tools") or [])
    if trail:
        lines.append(f"tools: {trail}")
    lines.append(f"next: run `dsh_worker.py inbox wait {task_id}` (or approve/reject/answer/cancel), then `dsh_worker.py verify --run-dir <run>`")
    return "\n".join(lines)


def command_run(args) -> int:
    as_json = getattr(args, "json", False)
    try:
        prep = _prepare(args)
    except SessionBusyError as exc:
        return _err(str(exc), 1, as_json=as_json, stage="session_busy")
    except (ValueError, OSError) as exc:
        return _err(str(exc), 1, as_json=as_json, stage="error")

    backend = getattr(args, "backend", "headless") or "headless"
    try:
        if backend == "inbox":
            return _execute_inbox(prep)
        return _execute_headless(prep)
    except SessionBusyError as exc:
        return _err(str(exc), 1, as_json=as_json, stage="session_busy")
    except (ValueError, OSError) as exc:
        return _err(str(exc), 1, as_json=as_json, stage="error")


def command_status(args) -> int:
    """Live or post-run read-only progress probe for a run-dir."""
    run_dir = Path(args.run_dir).resolve()
    proc_file = run_dir / "process.json"
    sum_file = run_dir / "summary.json"
    ev_file = run_dir / "events.ndjson"
    req_file = run_dir / "request.json"
    if not proc_file.is_file() and not sum_file.is_file():
        return _err(f"no process.json or summary.json in {run_dir}", 1, as_json=args.json)

    proc_info = json.loads(proc_file.read_text(encoding="utf-8")) if proc_file.is_file() else {}
    req_info = json.loads(req_file.read_text(encoding="utf-8")) if req_file.is_file() else {}
    if sum_file.is_file():
        summary = json.loads(sum_file.read_text(encoding="utf-8"))
        stage = _stage_of_summary(summary)
        out = {
            "stage": stage,
            "alive": False,
            "backend": summary.get("backend") or proc_info.get("backend") or "headless",
            "sessionId": summary.get("sessionId"),
            "elapsedSec": int(round((summary.get("durationMs") or 0) / 1000)),
            "phase": "finished",
            "toolCallCount": summary.get("toolCallCount", 0),
            "toolErrorCount": summary.get("toolErrorCount", 0),
            "toolErrorCodes": summary.get("toolErrorCodes") or [],
            "recentTools": summary.get("recentTools") or [],
            "lastContextTokens": summary.get("lastContextTokens"),
            "contextWindow": summary.get("contextWindow"),
            "contextRatio": summary.get("contextRatio"),
            "routeCheck": summary.get("routeCheck"),
            "executionCompleted": summary.get("executionCompleted"),
            "deliverableReady": summary.get("deliverableReady"),
        }
        if args.json:
            _emit_json(out)
        else:
            print(format_run_compact(summary, "", include_answer=False))
        return 0

    # Live run inspection
    pid = int(proc_info.get("pid") or 0)
    alive = _is_pid_alive(pid) if pid else False
    started_ms = proc_info.get("startedMs")
    now_ms = int(time.time() * 1000)
    elapsed_sec = max(0, int(round((now_ms - started_ms) / 1000))) if isinstance(started_ms, (int, float)) else 0
    lines = ev_file.read_text(encoding="utf-8", errors="replace").splitlines() if ev_file.is_file() else []
    scanned = scan_events(lines)
    if ev_file.is_file():
        try:
            idle_sec = max(0, int(round(time.time() - ev_file.stat().st_mtime)))
        except OSError:
            idle_sec = elapsed_sec
    else:
        idle_sec = elapsed_sec

    state = proc_info.get("state") or ("running" if alive else "stopped")
    stage = "running" if alive else ("cancelled" if state == "cancelled" else "error")
    home = Path(req_info.get("dshHome") or str(Path.home() / ".dsh"))
    model = ((req_info.get("requestedRoute") or {}).get("model"))
    cw = _configured_context_window(home, model)
    ratio = _compute_context_ratio(scanned.get("lastContextTokens"), cw)

    out = {
        "stage": stage,
        "backend": proc_info.get("backend") or "headless",
        "pid": pid or None,
        "alive": alive,
        "state": state,
        "sessionId": scanned.get("sessionId") or proc_info.get("session"),
        "elapsedSec": elapsed_sec,
        "idleSec": idle_sec,
        "phase": scanned.get("phase"),
        "steps": scanned.get("steps", 0),
        "toolCallCount": scanned.get("toolCallCount", 0),
        "toolErrorCount": scanned.get("toolErrorCount", 0),
        "toolErrorCodes": scanned.get("toolErrorCodes") or [],
        "lastTool": scanned.get("lastTool"),
        "recentTools": scanned.get("recentTools") or [],
        "lastContextTokens": scanned.get("lastContextTokens"),
        "contextWindow": cw,
        "contextRatio": ratio,
    }
    if args.json:
        _emit_json(out)
    else:
        parts = [
            stage,
            f"backend={out['backend']}",
            f"alive={str(alive).lower()}",
            f"elapsed={elapsed_sec}s",
            f"idle={idle_sec}s",
            f"phase={out['phase']}",
            f"calls={out['toolCallCount']}",
            f"steps={out['steps']}",
        ]
        if out["pid"]:
            parts.insert(2, f"pid={out['pid']}")
        if out["sessionId"]:
            parts.append(f"sid={out['sessionId']}")
        if out["toolErrorCount"] > 0:
            codes = ",".join(out["toolErrorCodes"])
            parts.append(f"tool_errs={out['toolErrorCount']}({codes})" if codes else f"tool_errs={out['toolErrorCount']}")
        ctx = _format_context(out["lastContextTokens"], cw, ratio)
        if ctx:
            parts.append(f"ctx={ctx}")
        text_lines = [" ".join(parts)]
        trail = format_tool_trail(out["recentTools"])
        if trail:
            text_lines.append(f"tools: {trail}")
        print("\n".join(text_lines))
    return 0


def command_pull(args) -> int:
    run_dir = Path(args.run_dir).resolve()
    try:
        if args.meta:
            summary = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
            if getattr(args, "json", False):
                _emit_json(summary)
            else:
                print(format_run_compact(summary, "", include_answer=False))
            return 0
        if args.events_digest:
            ev_path = run_dir / "events.ndjson"
            err_path = run_dir / "stderr.log"
            lines = ev_path.read_text(encoding="utf-8", errors="replace").splitlines() if ev_path.is_file() else []
            stderr_tail = ""
            if err_path.is_file():
                stderr_tail = err_path.read_text(encoding="utf-8", errors="replace")[-500:].strip()
            digest = digest_events(lines, max_items=args.max_events)
            payload = {"events": digest, "stderrTail": stderr_tail}
            if getattr(args, "json", False):
                _emit_json(payload)
            else:
                print(f"digest count={len(digest)}")
                for ev in digest:
                    kind = ev.get("type")
                    if kind == "tool_call":
                        hint = f"({ev['hint']})" if ev.get("hint") else ""
                        print(f"  call {ev.get('tool')}{hint} keys={','.join(ev.get('inputKeys') or [])}")
                    elif kind == "tool_result":
                        err_code = f" code={ev['errorCode']}" if ev.get("errorCode") else ""
                        print(f"  res  {ev.get('tool') or '?'} status={ev.get('status')}{err_code}")
                    elif kind == "status":
                        print(f"  stat {ev.get('phase')} turn={ev.get('turn')}")
                    else:
                        print(f"  {kind} reason={ev.get('reason')} hasText={ev.get('hasText')}")
                if stderr_tail:
                    print(f"stderr: {_compact_inline(stderr_tail, 300)}")
            return 0
        text = (run_dir / "answer.txt").read_text(encoding="utf-8")
    except (OSError, ValueError) as exc:
        return _err(f"cannot read completed run: {exc}", 1, as_json=getattr(args, "json", False))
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
    headless_ready = bool(exe_path and cli_path and (cred_store or key_env_present))

    node_bin, node_ver = _detect_node()
    ep_path, ep_src = _resolve_inbox_endpoint(home, getattr(args, "inbox_endpoint", None))
    inbox_probe = _probe_inbox(ep_path)
    inbox_ready = bool(node_bin and BUNDLED_INBOX_SCRIPT.is_file() and inbox_probe["reachable"])
    desktop_route = _configured_desktop_default_route(home)
    default_route = {"provider": PROVIDER, "model": DEFAULT_MODEL, "reasoningEffort": DEFAULT_EFFORT}
    desktop_matches = bool(
        desktop_route
        and desktop_route.get("provider") == PROVIDER
        and desktop_route.get("model") == DEFAULT_MODEL
        and desktop_route.get("reasoningEffort") == DEFAULT_EFFORT
    )

    report = {
        "ok": headless_ready,
        "headlessReady": headless_ready,
        "inboxReady": inbox_ready,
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
        "defaultRoute": default_route,
        "desktopDefaultRoute": desktop_route,
        "desktopMatchesDefaultRoute": desktop_matches,
        "nodeAvailable": bool(node_bin),
        "nodeVersion": node_ver,
        "inboxScriptPresent": BUNDLED_INBOX_SCRIPT.is_file(),
        "inboxEndpointSource": ep_src,
        "inbox": inbox_probe,
        "errors": [e for e in (exe_err, cli_err) if e],
    }
    if getattr(args, "json", False):
        _emit_json(report)
    else:
        stage = "ok" if headless_ready else "error"
        inbox_state = f"online({inbox_probe['url']})" if inbox_ready else "offline"
        lines = [
            f"{stage} headless={'ready' if headless_ready else 'missing'} inbox={inbox_state}"
            f" zstd={'yes' if zstd_ok else 'no'} auth={'cred-store' if cred_store else ('env' if key_env_present else 'missing')}"
            f" gateway={base_url_source} node={node_ver or 'missing'}"
        ]
        if desktop_route and not desktop_matches:
            dr = f"{desktop_route.get('provider')}/{desktop_route.get('model')}/{desktop_route.get('reasoningEffort')}"
            lines.append(
                f"note: DSH Desktop default route is {dr} (differs from supervisor default"
                f" {PROVIDER}/{DEFAULT_MODEL}/{DEFAULT_EFFORT}); headless enforces default route,"
                " while inbox backend inherits Desktop route"
            )
        if not inbox_ready and inbox_probe.get("error"):
            lines.append(f"inbox_note: {inbox_probe['error']}")
        for e in report["errors"]:
            lines.append(f"err: {e}")
        print("\n".join(lines))
    return 0 if headless_ready else 1


def command_cancel(args) -> int:
    run_dir = Path(args.run_dir).resolve()
    proc_file = run_dir / "process.json"
    sum_file = run_dir / "summary.json"
    req_file = run_dir / "request.json"
    if not proc_file.is_file():
        return _err(f"process.json not found in {run_dir}", 1, as_json=getattr(args, "json", False))
    info = json.loads(proc_file.read_text(encoding="utf-8"))
    req_info = json.loads(req_file.read_text(encoding="utf-8")) if req_file.is_file() else {}
    reason = getattr(args, "reason", None)

    if sum_file.is_file() or info.get("state") in ("finished", "timed_out", "interrupted", "cancelled"):
        payload = {
            "ok": True,
            "stage": "cancel",
            "alreadyFinished": True,
            "pid": info.get("pid"),
            "state": info.get("state"),
            "reason": reason,
        }
        if getattr(args, "json", False):
            _emit_json(payload)
        else:
            print(f"cancel outcome=already_finished state={info.get('state')}")
        return 0

    if info.get("backend") == "inbox" and info.get("taskId"):
        node_bin, _ = _detect_node()
        if not node_bin or not BUNDLED_INBOX_SCRIPT.is_file():
            return _err("cannot cancel inbox task: node or dsh-inbox.mjs missing", 2, as_json=getattr(args, "json", False))
        cmd = [node_bin, str(BUNDLED_INBOX_SCRIPT), "cancel", str(info["taskId"])]
        if reason:
            cmd += ["--reason", reason]
        if getattr(args, "json", False):
            cmd.append("--json")
        res = subprocess.run(cmd, check=False)
        info.update({"cancelled": _now(), "cancelReason": reason, "state": "cancelled"})
        _write_text(proc_file, json.dumps(info) + "\n")
        return res.returncode

    pid = int(info.get("pid") or 0)
    killed = _kill_process_tree(pid)
    ev_file = run_dir / "events.ndjson"
    lines = ev_file.read_text(encoding="utf-8", errors="replace").splitlines() if ev_file.is_file() else []
    scanned = scan_events(lines)
    session_id = scanned.get("sessionId") or info.get("session")
    tool_calls = scanned.get("toolCallCount", 0)
    polluted = bool(session_id and tool_calls == 0)

    home = Path(req_info.get("dshHome") or str(Path.home() / ".dsh"))
    if info.get("session"):
        _release_session_lock(_session_lock_path(home, info["session"]))

    info.update({
        "cancelled": _now(),
        "cancelReason": reason,
        "killedTree": killed,
        "toolCallCount": tool_calls,
        "sessionPolluted": polluted,
        "state": "cancelled",
    })
    _write_text(proc_file, json.dumps(info) + "\n")
    payload = {
        "ok": killed,
        "stage": "cancel",
        "alreadyFinished": False,
        "pid": pid,
        "killedTree": killed,
        "sessionId": session_id,
        "toolCallCount": tool_calls,
        "sessionPolluted": polluted,
        "reason": reason,
    }
    if getattr(args, "json", False):
        _emit_json(payload)
    else:
        parts = [
            "cancel",
            f"pid={pid}",
            f"killed={str(killed).lower()}",
            f"calls={tool_calls}",
        ]
        if polluted:
            parts.append("polluted=true")
        if reason:
            parts.append(f"reason={json.dumps(reason, ensure_ascii=False)}")
        print(" ".join(parts))
        if polluted:
            print("warning: session_polluted (0 tool calls); start a fresh session instead of reusing --session")
    return 0 if killed else 1


def command_verify(args) -> int:
    """Independent post-turn route verification against DSH v4 session logs."""
    home = Path(args.dsh_home or os.environ.get("DSH_HOME") or str(Path.home() / ".dsh")).resolve()
    session_id = args.session
    since_ms = args.since_ms
    requested = {
        "provider": args.provider or PROVIDER,
        "model": args.model or DEFAULT_MODEL,
        "reasoning_effort": resolve_effort(args.effort or DEFAULT_EFFORT),
    }

    if args.run_dir:
        rd = Path(args.run_dir).resolve()
        req_file = rd / "request.json"
        proc_file = rd / "process.json"
        sum_file = rd / "summary.json"
        if req_file.is_file():
            req = json.loads(req_file.read_text(encoding="utf-8"))
            home = Path(req.get("dshHome") or str(home))
            if not args.model and not args.provider and not args.effort and isinstance(req.get("requestedRoute"), dict):
                requested = req["requestedRoute"]
        if proc_file.is_file():
            pi = json.loads(proc_file.read_text(encoding="utf-8"))
            since_ms = since_ms if since_ms is not None else pi.get("startedMs")
            session_id = session_id or pi.get("session")
        if sum_file.is_file():
            su = json.loads(sum_file.read_text(encoding="utf-8"))
            session_id = session_id or su.get("sessionId")
            since_ms = since_ms if since_ms is not None else su.get("startedMs")

    if not session_id:
        return _err("session id required (pass --session or --run-dir with a recorded session)", 1, as_json=args.json)

    actual = actual_route(home, session_id, since_ms=since_ms)
    rcheck = route_check(actual, requested)
    payload = {
        "stage": "verified" if rcheck == "VERIFIED" else ("route_mismatch" if rcheck == "MISMATCH" else "unverified"),
        "sessionId": session_id,
        "sinceMs": since_ms,
        "requestedRoute": requested,
        "actualRoute": actual,
        "routeCheck": rcheck,
    }
    if args.json:
        _emit_json(payload)
    else:
        obs = (actual or {}).get("observations") or []
        actual_desc = ",".join(f"{r.get('provider')}/{r.get('model')}/{r.get('reasoningEffort')}" for r in obs) or "none"
        req_desc = f"{requested['provider']}/{requested['model']}/{requested['reasoning_effort']}"
        print(f"{payload['stage']} sid={session_id} route={rcheck} requested={req_desc} actual={actual_desc}")
    return 0 if rcheck == "VERIFIED" else 1


def command_inbox(args) -> int:
    """Direct UTF-8 passthrough to bundled dsh-inbox.mjs (status/sessions/wait/approve/reject/answer/cancel/remotes)."""
    node_bin, _ = _detect_node()
    if not node_bin:
        return _err("node executable not found; dsh-task-inbox client requires Node.js >= 22", 2, stage="unreachable")
    if not BUNDLED_INBOX_SCRIPT.is_file():
        return _err(f"bundled dsh-inbox.mjs not found at {BUNDLED_INBOX_SCRIPT}", 2, stage="unreachable")
    passthrough = list(args.inbox_args or [])
    if passthrough and passthrough[0] == "--":
        passthrough = passthrough[1:]
    if not passthrough:
        passthrough = ["--help"]
    proc = subprocess.run([node_bin, str(BUNDLED_INBOX_SCRIPT), *passthrough], check=False)
    return proc.returncode


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Antigravity supervisor -> DSH worker bridge (headless & dsh-task-inbox)")
    sub = p.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="run a task in DSH headless or dsh-task-inbox and wait for it")
    run.add_argument("--backend", default="headless", choices=BACKEND_CHOICES, help="execution backend (default: headless)")
    run.add_argument("--cwd", help="absolute workspace/project directory")
    run.add_argument("--remote", help="remote target <machine>:/<path> (inbox backend only; mutually exclusive with --cwd)")
    run.add_argument("--task-file", required=True, help="UTF-8 task contract file (BOM-safe)")
    run.add_argument("--run-dir", required=True, help="new output directory for this attempt")
    run.add_argument("--session", help="exact DSH session id to continue after a finished run")
    run.add_argument("--compact", action="store_true", help="compact named --session before dispatch (inbox backend only)")
    run.add_argument("--checkpoint", type=int, default=300, help="checkpoint interval in seconds (inbox backend, default: 300)")
    run.add_argument("--inbox-endpoint", help="explicit server.json path for inbox backend")
    run.add_argument(
        "--permission-mode",
        default="workspace-write",
        choices=("read-only", "workspace-write", "danger-full-access"),
    )
    run.add_argument("--timeout-sec", type=int, default=900, help="headless wall-clock timeout in seconds (0 disables)")
    run.add_argument("--allow-empty-answer", action="store_true", help="exit 0 even when final answer text is empty")
    run.add_argument("--allow-desktop-route", action="store_true", help="inbox backend: accept DSH Desktop's configured route")
    run.add_argument("--no-wrap", action="store_true", help="send task file verbatim without runtime guardrail footer")
    run.add_argument("--no-answer", action="store_true", help="in compact text mode, omit printing answer body")
    run.add_argument("--max-chars", type=int, default=12000, help="max answer chars printed in compact text mode (0=unlimited)")
    run.add_argument("--json", action="store_true", help="output compact single-line JSON instead of dense text")
    run.add_argument("--dsh-home", help="DSH home (default: DSH_HOME or ~/.dsh)")
    run.add_argument("--dsh-exe", help="path to DeepSeek Harness.exe")
    run.add_argument("--dsh-cli", help="DSH package or bin.js path")
    run.add_argument("--dsh-base-url", default="", help="optional DSH-compatible Messages base URL")
    run.add_argument(
        "--deepseek-api-key-env",
        default="DEEPSEEK_API_KEY",
        help="env var NAME (not its value) for an API key if no DSH credential store is used",
    )
    run.add_argument("--provider", default=PROVIDER, help="expected LLM provider (default: deepseek-official)")
    run.add_argument("--model", default=DEFAULT_MODEL, help="DeepSeek model id (default: deepseek-v4.1-flash)")
    run.add_argument(
        "--effort",
        default=DEFAULT_EFFORT,
        choices=EFFORT_CHOICES,
        help="reasoning effort or explicit tier alias (default: max; aliases: fast->low, default/strict->max, auto)",
    )
    run.set_defaults(func=command_run)

    st = sub.add_parser("status", help="read-only live or post-run progress probe for a run-dir")
    st.add_argument("--run-dir", required=True)
    st.add_argument("--json", action="store_true", help="output compact single-line JSON")
    st.set_defaults(func=command_status)

    pull = sub.add_parser("pull", help="read a completed run result")
    pull.add_argument("--run-dir", required=True)
    pull.add_argument("--meta", action="store_true", help="show status metadata instead of answer")
    pull.add_argument("--events-digest", action="store_true", help="show content-free tool/error digest and stderr tail")
    pull.add_argument("--max-events", type=int, default=80, help="max events in --events-digest")
    pull.add_argument("--full", action="store_true", help="show full final answer")
    pull.add_argument("--max-chars", type=int, default=12000)
    pull.add_argument("--json", action="store_true", help="output compact single-line JSON for --meta / --events-digest")
    pull.set_defaults(func=command_pull)

    doc = sub.add_parser("doctor", help="read-only preflight check for headless CLI, dsh-task-inbox, auth, gateway and zstandard")
    doc.add_argument("--dsh-home", help="DSH home (default: DSH_HOME or ~/.dsh)")
    doc.add_argument("--dsh-exe", help="path to DeepSeek Harness.exe")
    doc.add_argument("--dsh-cli", help="DSH package or bin.js path")
    doc.add_argument("--inbox-endpoint", help="explicit server.json path for inbox probe")
    doc.add_argument("--deepseek-api-key-env", default="DEEPSEEK_API_KEY")
    doc.add_argument("--json", action="store_true", help="output compact single-line JSON")
    doc.set_defaults(func=command_doctor)

    can = sub.add_parser("cancel", help="terminate an active worker process tree or inbox task")
    can.add_argument("--run-dir", required=True)
    can.add_argument("--reason", help="short explanation recorded for audit trail")
    can.add_argument("--json", action="store_true", help="output compact single-line JSON")
    can.set_defaults(func=command_cancel)

    ver = sub.add_parser("verify", help="independently verify session route from DSH v4 logs")
    ver.add_argument("--run-dir", help="run directory to read session/sinceMs/requestedRoute from")
    ver.add_argument("--session", help="DSH session id")
    ver.add_argument("--since-ms", type=int, help="turn start epoch milliseconds")
    ver.add_argument("--dsh-home", help="DSH home (default: DSH_HOME or ~/.dsh)")
    ver.add_argument("--provider", help="expected provider")
    ver.add_argument("--model", help="expected model")
    ver.add_argument("--effort", choices=EFFORT_CHOICES, help="expected reasoning effort")
    ver.add_argument("--json", action="store_true", help="output compact single-line JSON")
    ver.set_defaults(func=command_verify)

    ibx = sub.add_parser(
        "inbox",
        add_help=False,
        help="passthrough to bundled dsh-inbox.mjs (status/sessions/wait/approve/reject/answer/cancel/remotes)",
    )
    ibx.add_argument("inbox_args", nargs=argparse.REMAINDER)
    ibx.set_defaults(func=command_inbox)

    return p


def main(argv=None) -> int:
    _configure_utf8_stdio()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and raw_argv[0] == "inbox":
        ns = argparse.Namespace(inbox_args=raw_argv[1:])
        return command_inbox(ns)
    args = _parser().parse_args(raw_argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())

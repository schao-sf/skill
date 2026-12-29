#!/usr/bin/env python3
"""Read-only DSH v4 child route and bounded parent/child usage metrics."""
from __future__ import annotations

import argparse
import io
import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

TOKEN_FIELDS = ("inputTokens", "outputTokens", "cacheReadTokens", "cacheWriteTokens", "totalTokens")
PRICED_FIELDS = TOKEN_FIELDS[:4]
ROUTE_FIELDS = ("provider", "model", "reasoningEffort")


class MetricsError(Exception):
    pass


def _ms(value):
    """Return a millisecond timestamp, or None for missing/invalid input."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        if not math.isfinite(number):
            return None
        return int(number) if number.is_integer() else number
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return _ms(float(text))
        except ValueError:
            pass
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return int(round(parsed.timestamp() * 1000))
        except ValueError:
            return None
    return None


def _iter_lines(path):
    if path.name.endswith(".zstd"):
        import zstandard as zstd  # optional dependency
        with path.open("rb") as raw:
            with zstd.ZstdDecompressor().stream_reader(raw, read_across_frames=True) as reader:
                with io.TextIOWrapper(reader, encoding="utf-8") as text:
                    yield from text
    else:
        with path.open("r", encoding="utf-8") as text:
            yield from text


def load_session(directory, label):
    """Load a v4 session directory; return (header, unique events, warnings)."""
    directory = Path(directory)
    if not directory.is_dir():
        raise MetricsError("session directory not found")
    compressed = directory / "session.v4.jsonl.zstd"
    plain = directory / "session.v4.jsonl"
    warnings = []
    path = None
    if compressed.is_file():
        try:
            import zstandard  # noqa: F401
            path = compressed
        except ImportError:
            if plain.is_file():
                path = plain
                warnings.append(label + ": zstandard unavailable; used jsonl")
            else:
                raise MetricsError("zstandard unavailable for compressed session log")
    elif plain.is_file():
        path = plain
    else:
        raise MetricsError("session log not found")

    if path.resolve() != directory.resolve() / path.name:
        raise MetricsError("session log is a link")
    header = None
    events = []
    seen = set()
    bad = dup = no_seq = bad_time = 0
    try:
        for raw in _iter_lines(path):
            if not raw.strip():
                continue
            try:
                obj = json.loads(raw)
            except (ValueError, TypeError):
                if header is None:
                    raise MetricsError("invalid session header")
                bad += 1
                continue
            if header is None:
                if (not isinstance(obj, dict) or obj.get("type") != "session" or not isinstance(obj.get("id"), str) or not obj.get("id")):
                    raise MetricsError("invalid session header")
                header = obj
                continue
            if not isinstance(obj, dict) or not isinstance(obj.get("type"), str) or not obj.get("type"):
                bad += 1
                continue
            seq = obj.get("seq")
            key = None
            if seq is not None:
                try:
                    key = json.dumps(seq, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
                except (TypeError, ValueError):
                    key = None
            if key is not None:
                if key in seen:
                    dup += 1
                    continue
                seen.add(key)
            else:
                no_seq += 1
            stamp = _ms(obj.get("time"))
            if stamp is None:
                bad_time += 1
            if obj["type"] in ("assistant/message", "model/selection", "subagent/catalog",
                                "tool/ptc-dispatch-start", "ptc-dispatch-start", "turn/start", "turn/end", "step/end"):
                events.append({"type": obj["type"], "seq": seq, "data": obj.get("data"), "_ms": stamp})
    except MetricsError:
        raise
    except Exception as exc:
        raise MetricsError("unreadable or corrupt session log") from exc
    if header is None:
        raise MetricsError("invalid session header")
    if bad:
        warnings.append(label + ": skipped malformed event line(s)")
    if dup:
        warnings.append(label + ": skipped duplicate seq event(s)")
    if no_seq:
        warnings.append(label + ": event(s) without seq could not be deduplicated")
    if bad_time:
        warnings.append(label + ": event time missing or invalid; excluded from bounded stats when bounded")
    return header, events, warnings


def _scoped(events, since_ms):
    if since_ms is None:
        return list(events)
    return [e for e in events if e["_ms"] is not None and e["_ms"] >= since_ms]


def _elapsed(events, since_ms=None, created_ms=None):
    times = [e["_ms"] for e in events if e["_ms"] is not None]
    starts = [v for v in (since_ms, created_ms) if v is not None]
    if not times or not starts:
        return None
    return max(0, max(times) - max(starts))


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return value


def _load_rates(path):
    if not path:
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            loaded = json.load(fh)
    except Exception as exc:
        raise MetricsError("invalid or unreadable rates file") from exc
    if not isinstance(loaded, dict):
        raise MetricsError("invalid rates file")
    return loaded


def _rate_for(rates, provider, model):
    if rates is None or not isinstance(provider, str) or not isinstance(model, str):
        return None
    entry = rates.get(provider + "/" + model)
    if entry is None:
        nested = rates.get(provider)
        if isinstance(nested, dict):
            entry = nested.get(model)
    if not isinstance(entry, dict):
        return None
    out = {}
    for key in PRICED_FIELDS:
        value = _number(entry.get(key))
        if value is None:
            return None
        out[key] = value
    return out


def _price(usage, rates, provider, model):
    rate = _rate_for(rates, provider, model)
    if rate is None or any(_number(usage.get(k)) is None for k in PRICED_FIELDS):
        return None
    try:
        return sum(usage.get(key, 0) * rate[key] / 1_000_000 for key in PRICED_FIELDS)
    except (KeyError, TypeError):
        return None


def _verdict(actual, seen, expected, replied):
    known = [actual.get(key) for key in ROUTE_FIELDS]
    if any(value is not None and value != expected[key] for value, key in zip(known, ROUTE_FIELDS)):
        verdict = "MISMATCH"
    elif not seen or any(value is None for value in known):
        verdict = "UNVERIFIED"
    else:
        verdict = "VERIFIED"
    return {"verdict": verdict, "actual": actual, "expected": expected, "replied": replied}


def _safe_child_id(value):
    if not isinstance(value, str) or not value or value in (".", ".."):
        return False
    if any(ch in value for ch in ("/", "\\", ":", "\x00")):
        return False
    return Path(value).name == value and not Path(value).is_absolute()


def _resolve_child(parent_events, worker):
    """Resolve a unique childId; never cross names or parent routes."""
    matches = {}
    unsafe = 0
    for event in parent_events:
        if event["type"] != "subagent/catalog":
            continue
        data = event.get("data")
        if not isinstance(data, dict) or data.get("name") != worker:
            continue
        child_id = data.get("childId")
        if _safe_child_id(child_id):
            matches.setdefault(child_id, []).append(event)
        else:
            unsafe += 1
    warnings = []
    if unsafe:
        return None, ["rejected unsafe childId link(s)"]
    if not matches:
        warnings.append("no child link found for worker")
        return None, warnings
    if len(matches) > 1:
        warnings.append("ambiguous child links for worker; do not pick a recent link")
        return None, warnings
    child_id = next(iter(matches))
    return child_id, warnings


def _tool_starts(events):
    return sum(1 for e in events if e["type"] in ("tool/ptc-dispatch-start", "ptc-dispatch-start"))


def _child_events(directory, child_id, since_ms, warnings):
    """Load the sibling child directory and verify its header id."""
    try:
        parent_path = Path(directory).resolve(strict=True)
    except OSError:
        warnings.append("parent session directory not found")
        return None, None
    base = parent_path.parent
    child_path = base / child_id
    try:
        resolved = child_path.resolve(strict=True)
    except OSError:
        warnings.append("sibling child session directory not found")
        return None, None
    # DSH stores a child session in a sibling directory, not below its parent.
    if resolved != child_path or not resolved.is_dir():
        warnings.append("child path rejected outside sibling session directories")
        return None, None
    try:
        header, events, extra = load_session(resolved, "child")
    except MetricsError as exc:
        warnings.append("child session: " + str(exc))
        return None, None
    warnings.extend(extra)
    if header.get("id") != child_id:
        warnings.append("child session id does not match linked childId")
        return None, None
    return header, _scoped(events, since_ms)


def _summarize(events, since_ms, created, rates):
    """Use the active route at each billable event, including selections before the window."""
    active = {}
    selected = None
    messages = []
    costs = []
    replied = False
    used_routes = []
    scoped = _scoped(events, since_ms)
    for event in events:
        data = event["data"] if isinstance(event["data"], dict) else {}
        if event["type"] == "model/selection":
            active = {k: data.get(k) if isinstance(data.get(k), str) else None for k in ROUTE_FIELDS}
            selected = {"seq": event["seq"], "time": event["_ms"]}
        if event["_ms"] is None or event["_ms"] < since_ms or event["type"] != "assistant/message":
            continue
        used_routes.append(active)
        usage = data.get("usage") or {}
        usage = usage if isinstance(usage, dict) else {}
        messages.append(usage)
        costs.append(_price(usage, rates, active.get("provider"), active.get("model")))
        content = (data.get("message") or {}).get("content") if isinstance(data.get("message"), dict) else None
        if isinstance(content, str):
            replied |= bool(content.strip())
        elif isinstance(content, list):
            replied |= any(isinstance(part, dict) and part.get("type") == "text" and
                           isinstance(part.get("text"), str) and part["text"].strip() != "" for part in content)
    totals = {}
    for key in TOKEN_FIELDS:
        values = [_number(msg.get(key)) for msg in messages]
        totals[key] = sum(values) if values and None not in values else None
    times = [e["_ms"] for e in scoped]
    start = max(since_ms, created or since_ms)
    result = {"startMs": start if times else None, "endMs": max(times, default=None),
              "elapsedMs": _elapsed(scoped, since_ms, created), "usage": totals,
              "assistantMessages": len(messages), "usageEvents": sum(bool(m) for m in messages),
              "toolDispatchStarts": _tool_starts(scoped), "replied": replied}
    return result, sum(costs) if costs and None not in costs else None, active, selected, used_routes


def _stats(directory, worker, expected, since_ms, rates, header, all_parent, warnings):
    parent_created = _ms(header.get("createdAt"))
    if header["id"] != Path(directory).resolve().name:
        raise MetricsError("parent session identity mismatch")
    start = since_ms if since_ms is not None else parent_created
    if start is None:
        raise MetricsError("missing start time")
    parent = _scoped(all_parent, start)
    child_id, link_warnings = _resolve_child(parent, worker)
    warnings.extend(link_warnings)
    child_header = child_events = None
    if child_id and child_id != header["id"]:
        child_header, child_events = _child_events(directory, child_id, start, warnings)
    parent_stats, pc, _, _, _ = _summarize(all_parent, start, parent_created, rates)
    child_created = _ms(child_header.get("createdAt")) if child_header else None
    child_stats, cc, actual, evidence, used = _summarize(child_events or [], start, child_created, rates)
    parent_stats["found"] = True
    child_stats.update(found=bool(child_header), id=child_id)
    route = _verdict(actual, bool(evidence), expected, child_stats["replied"])
    if any(any(not r.get(k) for k in ROUTE_FIELDS) for r in used):
        route["verdict"] = "UNVERIFIED"
    elif any(r != expected for r in used):
        route["verdict"] = "MISMATCH"
    if any("malformed" in w or "without seq" in w or "time missing" in w for w in warnings):
        route["verdict"] = "UNVERIFIED"
        pc = cc = None
    if since_ms is None:
        warnings.append("session-wide totals; pass --since-ms to verify a specific run")
        route["verdict"] = "UNVERIFIED"
    route["evidence"] = evidence
    route["reason"] = {"UNVERIFIED": "missing or ambiguous evidence", "MISMATCH": "route differs",
                       "VERIFIED": "child selection matches"}[route["verdict"]]
    return {"schemaVersion": 1, "ok": True, "worker": worker, "route": route, "parent": parent_stats, "child": child_stats,
            "window": {"sinceMs": start, "sinceSource": "argument" if since_ms is not None else "session",
                       "untilMs": max(parent_stats["endMs"] or start, child_stats["endMs"] or start)},
            "cost": {"currency": "USD", "estimated": True, "parent": pc, "child": cc,
                     "total": pc + cc if pc is not None and cc is not None else None},
            "warnings": warnings}


def _report(args, expected, rates):
    header, events, warnings = load_session(args.session_dir, "parent")
    names = list(dict.fromkeys(args.worker))
    records = [_stats(args.session_dir, name, expected, args.since_ms, rates,
                      header, events, list(warnings)) for name in names]
    if len(names) == 1:
        return records[0]
    parent = records[0]["parent"]
    children = {}
    for item in records:
        key = item["child"]["id"] or ("missing", item["worker"])
        children.setdefault(key, item)
    def add(values):
        return sum(values) if None not in values else None
    sides = [parent] + [r["child"] for r in children.values()]
    totals = {key: add([s["usage"][key] for s in sides]) for key in TOKEN_FIELDS}
    pc = records[0]["cost"]["parent"]
    cc = add([r["cost"]["child"] for r in children.values()])
    return {"schemaVersion": 1, "ok": True, "parent": parent, "usage": totals,
            "workers": [{key: r[key] for key in ("worker", "route", "child", "warnings")} for r in records],
            "elapsedMs": max(r["window"]["untilMs"] for r in records) - records[0]["window"]["sinceMs"],
            "cost": {"currency": "USD", "estimated": True, "parent": pc, "child": cc, "total": add([pc, cc])}}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Verify DSH v4 child route and usage metrics (read-only).")
    parser.add_argument("--session-dir", required=True)
    parser.add_argument("--worker", action="append", required=True)
    parser.add_argument("--provider", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--effort", required=True)
    parser.add_argument("--since-ms", type=int, default=None)
    parser.add_argument("--rates", default=None)
    args = parser.parse_args(argv)
    expected = {"provider": args.provider, "model": args.model, "reasoningEffort": args.effort}
    try:
        try:
            rates = _load_rates(args.rates)
        except MetricsError:
            rates = None
        result = _report(args, expected, rates)
        if args.rates and rates is None:
            result.setdefault("warnings", []).append("invalid or unreadable rates; cost unknown")
        print(json.dumps(result, ensure_ascii=True, sort_keys=True))
        return 0
    except Exception as exc:
        reason = str(exc) if isinstance(exc, MetricsError) else "unreadable data"
        print(json.dumps({"ok": False, "error": {"code": "unavailable", "message": reason},
                          "route": {"verdict": "UNVERIFIED", "replied": False}}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Capture and check a read-only file baseline for one target directory.

Only standard-library Python 3.10+ is used. The snapshot stores SHA-256 hashes,
never file contents. Links and reparse points are recorded without traversal;
.git entries are excluded at every depth. Optional `--exclude-caches` and
`--exclude-dir <name>` skip ephemeral test/bytecode caches or heavy vendor trees
deterministically across capture and check.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import stat
import sys
from typing import Any

FORMAT = "dsh-supervisor-baseline"
VERSION = 1
ALGORITHM = "sha256"
CHUNK_SIZE = 1024 * 1024
REPARSE_POINT = 0x400  # FILE_ATTRIBUTE_REPARSE_POINT on Windows
HEX_DIGITS = frozenset("0123456789abcdef")
CACHE_DIR_NAMES = frozenset({
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".hypothesis",
})
CACHE_FILE_SUFFIXES = (".pyc", ".pyo")


class BaselineError(Exception):
    """A classified, content-free failure reported by the CLI."""

    def __init__(self, code: str, path: str | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.path = path


def _is_reparse(st: os.stat_result) -> bool:
    return bool(getattr(st, "st_file_attributes", 0) & REPARSE_POINT)


def _is_link_stat(st: os.stat_result) -> bool:
    return stat.S_ISLNK(st.st_mode) or _is_reparse(st)


def _is_git_name(name: str) -> bool:
    return name == ".git" or (os.name == "nt" and name.casefold() == ".git")


def _match_dir_name(name: str, patterns: frozenset[str]) -> bool:
    if name in patterns:
        return True
    if os.name == "nt":
        folded = name.casefold()
        return any(folded == p.casefold() for p in patterns)
    return False


def _is_ephemeral_cache_rel(rel: str) -> bool:
    parts = rel.split("/")
    for part in parts[:-1]:
        if _match_dir_name(part, CACHE_DIR_NAMES):
            return True
    leaf = parts[-1].casefold() if os.name == "nt" else parts[-1]
    return leaf.endswith(CACHE_FILE_SUFFIXES)


def _norm(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))


def _is_within(path: str, root: str) -> bool:
    try:
        return os.path.commonpath([_norm(path), _norm(root)]) == _norm(root)
    except (ValueError, OSError):
        return False


def _resolve_target(target: str) -> tuple[str, str]:
    """Return the absolute and real target directory paths."""
    try:
        target_abs = os.path.abspath(os.fspath(target))
    except (TypeError, ValueError, OSError):
        raise BaselineError("target_missing")
    try:
        st = os.stat(target_abs)
    except FileNotFoundError:
        raise BaselineError("target_missing")
    except NotADirectoryError:
        raise BaselineError("target_not_directory")
    except OSError:
        raise BaselineError("target_unreadable")
    if not stat.S_ISDIR(st.st_mode):
        raise BaselineError("target_not_directory")
    try:
        target_real = os.path.realpath(target_abs)
    except (ValueError, OSError):
        raise BaselineError("target_unreadable")
    return target_abs, target_real


def _snapshot_context(snapshot: str, target_abs: str, target_real: str) -> tuple[str, str]:
    """Return absolute and real snapshot paths, rejecting any in-target alias."""
    try:
        snap_abs = os.path.abspath(os.fspath(snapshot))
        snap_real = os.path.realpath(snap_abs)
    except (TypeError, ValueError, OSError):
        raise BaselineError("snapshot_invalid")
    roots = (target_abs, target_real)
    for candidate in (snap_abs, snap_real):
        for root in roots:
            if _is_within(candidate, root):
                raise BaselineError("snapshot_inside_target")
    return snap_abs, snap_real


def _is_valid_rel(rel: Any) -> bool:
    if not isinstance(rel, str) or not rel or rel.startswith("/"):
        return False
    if os.name == "nt" and (":" in rel or chr(92) in rel):
        return False
    for part in rel.split("/"):
        if part in ("", ".", "..") or _is_git_name(part):
            return False
    return True


def _is_valid_dir_token(name: Any) -> bool:
    if not isinstance(name, str) or not name:
        return False
    if "/" in name or chr(92) in name or ":" in name or name in (".", ".."):
        return False
    return True


def _is_hash(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(ch in HEX_DIGITS for ch in value)
    )


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise BaselineError("snapshot_invalid")
        result[key] = value
    return result


def _validate_snapshot(doc: Any) -> tuple[dict[str, dict[str, Any]], frozenset[str], bool]:
    if not isinstance(doc, dict):
        raise BaselineError("snapshot_invalid")
    allowed_keys = {"format", "version", "algorithm", "entries"}
    extra_keys = set(doc.keys()) - allowed_keys
    if not allowed_keys.issubset(doc.keys()) or not extra_keys.issubset({"excludedDirs", "excludeCaches"}):
        raise BaselineError("snapshot_invalid")
    if doc.get("format") != FORMAT or doc.get("algorithm") != ALGORITHM:
        raise BaselineError("snapshot_invalid")
    version = doc.get("version")
    if type(version) is not int or version != VERSION:
        raise BaselineError("snapshot_invalid")
    excl_dirs_raw = doc.get("excludedDirs", [])
    if not isinstance(excl_dirs_raw, list) or not all(_is_valid_dir_token(x) for x in excl_dirs_raw):
        raise BaselineError("snapshot_invalid")
    excl_caches = doc.get("excludeCaches", False)
    if type(excl_caches) is not bool:
        raise BaselineError("snapshot_invalid")
    raw_entries = doc.get("entries")
    if not isinstance(raw_entries, dict):
        raise BaselineError("snapshot_invalid")
    entries: dict[str, dict[str, Any]] = {}
    for rel, item in raw_entries.items():
        if not _is_valid_rel(rel) or not isinstance(item, dict):
            raise BaselineError("snapshot_invalid")
        kind = item.get("kind")
        if kind == "file":
            if set(item.keys()) != {"kind", "sha256", "size"}:
                raise BaselineError("snapshot_invalid")
            size = item.get("size")
            if type(size) is not int or size < 0 or not _is_hash(item.get("sha256")):
                raise BaselineError("snapshot_invalid")
            entries[rel] = {"kind": "file", "sha256": item["sha256"], "size": size}
        elif kind == "link":
            if set(item.keys()) != {"kind", "sha256"}:
                raise BaselineError("snapshot_invalid")
            if not _is_hash(item.get("sha256")):
                raise BaselineError("snapshot_invalid")
            entries[rel] = {"kind": "link", "sha256": item["sha256"]}
        else:
            raise BaselineError("snapshot_invalid")
    return entries, frozenset(excl_dirs_raw), excl_caches


def _read_snapshot(snapshot_abs: str) -> tuple[dict[str, dict[str, Any]], frozenset[str], bool]:
    try:
        st = os.lstat(snapshot_abs)
    except FileNotFoundError:
        raise BaselineError("snapshot_missing")
    except (OSError, ValueError):
        raise BaselineError("snapshot_unreadable")
    if _is_link_stat(st) or not stat.S_ISREG(st.st_mode):
        raise BaselineError("snapshot_not_regular")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(snapshot_abs, flags)
    except FileNotFoundError:
        raise BaselineError("snapshot_missing")
    except OSError:
        raise BaselineError("snapshot_unreadable")
    try:
        with os.fdopen(fd, "rb") as handle:
            data = handle.read()
    except OSError:
        raise BaselineError("snapshot_unreadable")
    try:
        text = data.decode("utf-8")
        doc = json.loads(text, object_pairs_hook=_reject_duplicate_keys)
    except BaselineError:
        raise
    except (ValueError, TypeError, RecursionError):
        raise BaselineError("snapshot_invalid")
    return _validate_snapshot(doc)


def _link_entry(path: str, rel: str) -> dict[str, Any]:
    try:
        target = os.readlink(path)
    except (OSError, ValueError):
        raise BaselineError("unreadable_entry", rel)
    raw = target if isinstance(target, bytes) else os.fsencode(target)
    return {"kind": "link", "sha256": hashlib.sha256(raw).hexdigest()}


def _file_entry(path: str, rel: str, root_real: str) -> dict[str, Any]:
    try:
        st_before = os.lstat(path)
    except OSError:
        raise BaselineError("unreadable_entry", rel)
    if _is_link_stat(st_before) or not stat.S_ISREG(st_before.st_mode):
        raise BaselineError("entry_changed", rel)
    try:
        real = os.path.realpath(path)
    except OSError:
        raise BaselineError("entry_changed", rel)
    if not _is_within(real, root_real):
        raise BaselineError("entry_changed", rel)
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        raise BaselineError("unreadable_entry", rel)
    digest = hashlib.sha256()
    size = 0
    try:
        st_open = os.fstat(fd)
        if not stat.S_ISREG(st_open.st_mode):
            raise BaselineError("entry_changed", rel)
        if (st_open.st_dev, st_open.st_ino) != (st_before.st_dev, st_before.st_ino):
            raise BaselineError("entry_changed", rel)
        while True:
            chunk = os.read(fd, CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
        st_after = os.fstat(fd)
        opened_id = (st_open.st_dev, st_open.st_ino, st_open.st_size, st_open.st_mtime_ns)
        after_id = (st_after.st_dev, st_after.st_ino, st_after.st_size, st_after.st_mtime_ns)
        if opened_id != after_id or size != st_open.st_size:
            raise BaselineError("entry_changed", rel)
    except OSError:
        raise BaselineError("unreadable_entry", rel)
    finally:
        try:
            os.close(fd)
        except OSError:
            pass
    return {"kind": "file", "sha256": digest.hexdigest(), "size": size}


def scan_target(
    root_real: str,
    *,
    excluded_dirs: frozenset[str] = frozenset(),
    exclude_caches: bool = False,
) -> dict[str, dict[str, Any]]:
    """Hash files and describe links below root_real without following links."""
    skip_dirs = set(excluded_dirs)
    if exclude_caches:
        skip_dirs.update(CACHE_DIR_NAMES)
    skip_frozen = frozenset(skip_dirs)

    entries: dict[str, dict[str, Any]] = {}
    stack: list[tuple[str, str]] = [("", root_real)]
    while stack:
        rel_dir, dir_path = stack.pop()
        try:
            real_dir = os.path.realpath(dir_path)
        except OSError:
            raise BaselineError("unreadable_entry", rel_dir)
        if not _is_within(real_dir, root_real):
            raise BaselineError("unreadable_entry", rel_dir)
        try:
            with os.scandir(dir_path) as iterator:
                children = list(iterator)
        except OSError:
            if rel_dir:
                raise BaselineError("unreadable_entry", rel_dir)
            raise BaselineError("target_unreadable")
        children.sort(key=lambda entry: entry.name)
        subdirs: list[tuple[str, str]] = []
        for child in children:
            name = child.name
            if _is_git_name(name):
                continue
            if skip_frozen and _match_dir_name(name, skip_frozen):
                continue
            if exclude_caches and (name.casefold() if os.name == "nt" else name).endswith(CACHE_FILE_SUFFIXES):
                continue
            rel = name if not rel_dir else rel_dir + "/" + name
            try:
                st = child.stat(follow_symlinks=False)
            except OSError:
                raise BaselineError("unreadable_entry", rel)
            if _is_link_stat(st):
                entries[rel] = _link_entry(child.path, rel)
            elif stat.S_ISDIR(st.st_mode):
                subdirs.append((rel, child.path))
            elif stat.S_ISREG(st.st_mode):
                entries[rel] = _file_entry(child.path, rel, root_real)
            else:
                raise BaselineError("unsupported_entry", rel)
        for item in reversed(subdirs):
            stack.append(item)
    return entries


def _encode_snapshot(
    entries: dict[str, dict[str, Any]],
    *,
    excluded_dirs: frozenset[str] = frozenset(),
    exclude_caches: bool = False,
) -> bytes:
    doc: dict[str, Any] = {
        "format": FORMAT,
        "version": VERSION,
        "algorithm": ALGORITHM,
        "entries": entries,
    }
    if excluded_dirs:
        doc["excludedDirs"] = sorted(excluded_dirs)
    if exclude_caches:
        doc["excludeCaches"] = True
    text = json.dumps(doc, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    return text.encode("utf-8")


def _write_new_snapshot(snapshot_abs: str, payload: bytes) -> None:
    parent = os.path.dirname(snapshot_abs) or os.curdir
    try:
        os.makedirs(parent, exist_ok=True)
    except OSError:
        raise BaselineError("snapshot_write_failed")
    if os.path.lexists(snapshot_abs):
        raise BaselineError("snapshot_exists")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(snapshot_abs, flags, 0o600)
    except FileExistsError:
        raise BaselineError("snapshot_exists")
    except OSError as exc:
        if exc.errno == errno.EEXIST:
            raise BaselineError("snapshot_exists")
        raise BaselineError("snapshot_write_failed")
    ok = False
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        ok = True
    except OSError:
        pass
    finally:
        if not ok:
            try:
                os.unlink(snapshot_abs)
            except OSError:
                pass
    if not ok:
        raise BaselineError("snapshot_write_failed")


def capture(
    target: str,
    snapshot: str,
    *,
    excluded_dirs: frozenset[str] = frozenset(),
    exclude_caches: bool = False,
) -> dict[str, Any]:
    """Create a new snapshot outside target; refuse overwriting it."""
    target_abs, target_real = _resolve_target(target)
    snap_abs, _ = _snapshot_context(snapshot, target_abs, target_real)
    if os.path.lexists(snap_abs):
        raise BaselineError("snapshot_exists")
    entries = scan_target(target_real, excluded_dirs=excluded_dirs, exclude_caches=exclude_caches)
    _write_new_snapshot(
        snap_abs,
        _encode_snapshot(entries, excluded_dirs=excluded_dirs, exclude_caches=exclude_caches),
    )
    links = sum(1 for item in entries.values() if item["kind"] == "link")
    result: dict[str, Any] = {"ok": True, "command": "capture", "entries": len(entries), "links": links}
    if excluded_dirs:
        result["excludedDirs"] = sorted(excluded_dirs)
    if exclude_caches:
        result["excludeCaches"] = True
    return result


def check(
    target: str,
    snapshot: str,
    *,
    excluded_dirs: frozenset[str] = frozenset(),
    exclude_caches: bool = False,
) -> dict[str, Any]:
    """Compare target state to a snapshot and report relative path deltas."""
    target_abs, target_real = _resolve_target(target)
    snap_abs, _ = _snapshot_context(snapshot, target_abs, target_real)
    expected, snap_excl_dirs, snap_excl_caches = _read_snapshot(snap_abs)
    effective_dirs = snap_excl_dirs | excluded_dirs
    effective_caches = snap_excl_caches or exclude_caches

    if effective_caches and not snap_excl_caches:
        expected = {k: v for k, v in expected.items() if not _is_ephemeral_cache_rel(k)}
    if effective_dirs - snap_excl_dirs:
        extra = effective_dirs - snap_excl_dirs
        expected = {
            k: v
            for k, v in expected.items()
            if not any(_match_dir_name(part, extra) for part in k.split("/")[:-1])
        }

    current = scan_target(target_real, excluded_dirs=effective_dirs, exclude_caches=effective_caches)
    added = sorted(set(current) - set(expected))
    removed = sorted(set(expected) - set(current))
    modified = sorted(
        rel for rel in (set(current) & set(expected)) if current[rel] != expected[rel]
    )
    changed = bool(added or removed or modified)
    result: dict[str, Any] = {
        "ok": True,
        "command": "check",
        "changed": changed,
        "added": added,
        "removed": removed,
        "modified": modified,
    }
    if effective_dirs:
        result["excludedDirs"] = sorted(effective_dirs)
    if effective_caches:
        result["excludeCaches"] = True
    return result


def _parse_cli(args: list[str]) -> tuple[str, str, str, frozenset[str], bool, bool]:
    if len(args) < 3 or args[0] not in ("capture", "check"):
        raise BaselineError("usage")
    command, target, snapshot = args[0], args[1], args[2]
    if target.startswith("-") or snapshot.startswith("-"):
        raise BaselineError("usage")
    excluded_dirs: set[str] = set()
    exclude_caches = False
    compact = False
    idx = 3
    while idx < len(args):
        tok = args[idx]
        if tok == "--exclude-caches":
            exclude_caches = True
            idx += 1
        elif tok == "--compact":
            compact = True
            idx += 1
        elif tok == "--exclude-dir":
            if idx + 1 >= len(args) or not _is_valid_dir_token(args[idx + 1]) or _is_git_name(args[idx + 1]):
                raise BaselineError("usage")
            excluded_dirs.add(args[idx + 1])
            idx += 2
        else:
            raise BaselineError("usage")
    return command, target, snapshot, frozenset(excluded_dirs), exclude_caches, compact


def _emit(payload: dict[str, Any], *, compact: bool = False) -> bool:
    if not compact:
        text = json.dumps(payload, ensure_ascii=True, separators=(",", ":")) + chr(10)
    else:
        if not payload.get("ok"):
            err = payload.get("error", "error")
            path = payload.get("path")
            head = f"error command={payload.get('command', 'usage')} err={err}"
            if path is not None:
                head += f" path={path}"
            text = head + chr(10)
        elif payload.get("command") == "capture":
            parts = [
                "captured",
                f"entries={payload.get('entries', 0)}",
                f"links={payload.get('links', 0)}",
            ]
            if payload.get("excludeCaches"):
                parts.append("caches=excluded")
            if payload.get("excludedDirs"):
                parts.append("excluded=" + ",".join(payload["excludedDirs"]))
            text = " ".join(parts) + chr(10)
        else:
            added = payload.get("added") or []
            removed = payload.get("removed") or []
            modified = payload.get("modified") or []
            if not payload.get("changed"):
                parts = ["clean"]
                if payload.get("excludeCaches"):
                    parts.append("caches=excluded")
                if payload.get("excludedDirs"):
                    parts.append("excluded=" + ",".join(payload["excludedDirs"]))
                text = " ".join(parts) + chr(10)
            else:
                lines = [f"changed added={len(added)} modified={len(modified)} removed={len(removed)}"]
                for rel in added:
                    lines.append(f"+ {rel}")
                for rel in modified:
                    lines.append(f"M {rel}")
                for rel in removed:
                    lines.append(f"- {rel}")
                text = chr(10).join(lines) + chr(10)
    try:
        sys.stdout.write(text)
        sys.stdout.flush()
    except (OSError, ValueError):
        return False
    return True


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    command = args[0] if args and args[0] in ("capture", "check") else "usage"
    want_compact = "--compact" in args
    try:
        cmd, target, snapshot, excluded_dirs, exclude_caches, compact = _parse_cli(args)
        if cmd == "capture":
            result = capture(target, snapshot, excluded_dirs=excluded_dirs, exclude_caches=exclude_caches)
        else:
            result = check(target, snapshot, excluded_dirs=excluded_dirs, exclude_caches=exclude_caches)
        if not _emit(result, compact=compact):
            return 2
        if cmd == "check" and result["changed"]:
            return 1
        return 0
    except BaselineError as exc:
        error: dict[str, Any] = {"ok": False, "command": command, "error": exc.code}
        if exc.path is not None:
            error["path"] = exc.path
        _emit(error, compact=want_compact)
        return 2
    except Exception:
        _emit({"ok": False, "command": command, "error": "internal_error"}, compact=want_compact)
        return 2


if __name__ == "__main__":
    sys.exit(main())

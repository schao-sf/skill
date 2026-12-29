#!/usr/bin/env python3
"""Independent unittest coverage for scripts/baseline.py (stdlib only)."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

SCRIPT = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "baseline.py"
)


def run(*args, cwd=None):
    proc = subprocess.run(
        [sys.executable, "-B", SCRIPT, *args],
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    return proc.returncode, proc.stdout, proc.stderr


class BaselineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.mkdtemp(prefix="baseline-test-")
        self.addCleanup(shutil.rmtree, self.temp, True)
        self.target = os.path.join(self.temp, "target")
        os.mkdir(self.target)
        self.snap = os.path.join(self.temp, "snap.json")

    def write(self, rel, text, root=None):
        path = os.path.join(root or self.target, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        return path

    def capture(self, target=None, snap=None):
        return run("capture", target or self.target, snap or self.snap)

    def check(self, target=None, snap=None):
        return run("check", target or self.target, snap or self.snap)

    def json_of(self, raw):
        self.assertEqual(raw.count(b"\n"), 1, raw)
        return json.loads(raw)

    def read_bytes(self, path):
        with open(path, "rb") as fh:
            return fh.read()

    def test_capture_check_unchanged_and_hidden_or_modified_files(self):
        self.write("tracked.txt", "alpha")
        self.write("nested/hidden/.note", "dot")
        self.write(".hidden", "hidden")
        rc, out, err = self.capture()
        self.assertEqual((rc, err), (0, b""), out)
        cap = self.json_of(out)
        self.assertEqual(cap, {"ok": True, "command": "capture", "entries": 3, "links": 0})
        rc, out, err = self.check()
        self.assertEqual((rc, err), (0, b""), out)
        self.assertEqual(self.json_of(out)["changed"], False)
        self.write("tracked.txt", "already modified")
        self.write("untracked.txt", "new")
        rc, out, err = self.check()
        self.assertEqual((rc, err), (1, b""), out)
        doc = self.json_of(out)
        self.assertEqual(doc["modified"], ["tracked.txt"])
        self.assertEqual(doc["added"], ["untracked.txt"])
        self.assertEqual(doc["removed"], [])

    def test_add_remove_modify_and_same_size_hash_change(self):
        self.write("keep.txt", "keep")
        self.write("drop.txt", "drop")
        self.write("same.txt", "aaaa")
        self.assertEqual(self.capture()[0], 0)
        self.write("drop.txt", "")  # marker
        os.unlink(os.path.join(self.target, "drop.txt"))
        self.write("same.txt", "bbbb")
        self.write("fresh/deep/new.txt", "new")
        rc, out, err = self.check()
        self.assertEqual(rc, 1, (out, err))
        self.assertEqual(err, b"")
        doc = self.json_of(out)
        self.assertEqual(
            doc,
            {
                "ok": True,
                "command": "check",
                "changed": True,
                "added": ["fresh/deep/new.txt"],
                "removed": ["drop.txt"],
                "modified": ["same.txt"],
            },
        )

    def test_git_metadata_excluded_but_git_named_lookalikes_included(self):
        self.write(".git/index", "must not be hashed or read")
        self.write(".git/objects/pack/data", "nope")
        self.write("sub/.git", "file named git")
        self.write(".gitignore", "ignored")
        self.write(".github/workflow.yml", "workflow")
        self.assertEqual(self.capture()[0], 0)
        with open(self.snap, "r", encoding="utf-8") as fh:
            doc = json.load(fh)
        self.assertEqual(set(doc["entries"]), {".gitignore", ".github/workflow.yml"})
        self.assertFalse(
            any(key == ".git" or key.startswith(".git/") or "/.git/" in key for key in doc["entries"])
        )
        # Changes or additions under .git must not be visible.
        self.write(".git/new-file", "new")
        os.unlink(os.path.join(self.target, ".git", "index"))
        rc, out, _ = self.check()
        self.assertEqual(rc, 0, out)
        self.write(".github/workflow.yml", "changed")
        self.assertEqual(self.check()[0], 1)

    def test_changed_content_reports_added_removed_modified_sorted(self):
        for name in ("z.txt", "a.txt", "m.txt"):
            self.write(name, name)
        self.assertEqual(self.capture()[0], 0)
        self.write("z.txt", "changed")
        self.write("a.txt", "changed")
        self.write("c.txt", "added")
        self.write("b.txt", "added")
        rc, out, _ = self.check()
        self.assertEqual(rc, 1)
        doc = self.json_of(out)
        self.assertEqual(doc["added"], ["b.txt", "c.txt"])
        self.assertEqual(doc["modified"], ["a.txt", "z.txt"])
        self.assertEqual(doc["removed"], [])

    def test_refuses_snapshot_inside_target_or_alias_thereof(self):
        self.write("a.txt", "a")
        inside = os.path.join(self.target, "snapshot.json")
        for command in (self.capture, self.check):
            rc, out, _ = command(snap=inside)
            self.assertEqual(rc, 2)
            self.assertEqual(self.json_of(out)["error"], "snapshot_inside_target")
            self.assertFalse(os.path.exists(inside))
        nested = os.path.join(self.target, "newdir", "x.json")
        self.assertEqual(self.capture(snap=nested)[0], 2)
        self.assertFalse(os.path.exists(os.path.dirname(nested)))
        # Dot-segment normalization must not bypass the inside-target check.
        alias = os.path.join(self.temp, "target", ".", "x.json")
        self.assertEqual(self.capture(snap=alias)[0], 2)

    def test_refuses_snapshot_inside_target_resolved_through_junction(self):
        if os.name != "nt":
            self.skipTest("Windows junction test")
        outside = os.path.join(self.temp, "outside")
        os.mkdir(outside)
        junction = os.path.join(self.target, "junction")
        made = subprocess.run(
            ["cmd.exe", "/d", "/c", "mklink", "/J", junction, outside],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        if made.returncode != 0:
            self.skipTest("cannot create junction")
        rc, out, _ = self.capture(snap=os.path.join(junction, "snap.json"))
        self.assertEqual(rc, 2)
        self.assertEqual(self.json_of(out)["error"], "snapshot_inside_target")
        self.assertFalse(os.path.exists(os.path.join(outside, "snap.json")))

    def test_refuses_to_overwrite_existing_snapshot(self):
        self.write("a.txt", "a")
        self.assertEqual(self.capture()[0], 0)
        before = self.read_bytes(self.snap)
        rc, out, _ = self.capture()
        self.assertEqual(rc, 2)
        self.assertEqual(self.json_of(out), {"ok": False, "command": "capture", "error": "snapshot_exists"})
        self.assertEqual(self.read_bytes(self.snap), before)
        # Even an empty existing file must not be overwritten.
        empty = os.path.join(self.temp, "empty.json")
        open(empty, "wb").close()
        rc, out, _ = self.capture(snap=empty)
        self.assertEqual((rc, self.json_of(out)["error"]), (2, "snapshot_exists"))
        self.assertEqual(os.path.getsize(empty), 0)

    def test_snapshot_misspelled_format_versions_and_duplicate_keys_rejected(self):
        self.write("a.txt", "a")
        self.assertEqual(self.capture()[0], 0)
        with open(self.snap, "rb") as fh:
            good = fh.read()
        cases = [
            b"",
            b"not json",
            b"{}",
            b"[]",
            b"null",
            good[:-1],
            good.replace(b'"version":1', b'"version":2'),
            good.replace(b'"sha256"', b'"md5"', 1),
            b'{"format":"dsh-supervisor-baseline","format":"dsh-supervisor-baseline","version":1,"algorithm":"sha256","entries":{}}',
            b'{"format":"dsh-supervisor-baseline","version":1,"algorithm":"sha256","entries":{"..":{"kind":"link","sha256":"' + b"0" * 64 + b'"}}}',
            b'{"format":"dsh-supervisor-baseline","version":1,"algorithm":"sha256","entries":{".git/x":{"kind":"link","sha256":"' + b"0" * 64 + b'"}}}',
            b'{"format":"dsh-supervisor-baseline","version":1,"algorithm":"sha256","entries":{"x":{"kind":"file","size":1,"sha256":"short"}}}',
        ]
        for index, payload in enumerate(cases):
            path = os.path.join(self.temp, "bad-%d.json" % index)
            with open(path, "wb") as fh:
                fh.write(payload)
            rc, out, err = self.check(snap=path)
            self.assertEqual(rc, 2, (index, out, err))
            self.assertEqual(self.json_of(out)["error"], "snapshot_invalid", (index, out))

    def test_handmade_valid_snapshot_without_full_hash_and_wrong_tree_state(self):
        # Snapshot hash values are trusted as recorded, not recomputed from files.
        self.write("x.txt", "x")
        payload = {
            "format": "dsh-supervisor-baseline",
            "version": 1,
            "algorithm": "sha256",
            "entries": {"x.txt": {"kind": "file", "sha256": "0" * 64, "size": 1}},
        }
        with open(self.snap, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
        rc, out, _ = self.check()
        self.assertEqual(rc, 1)
        self.assertEqual(self.json_of(out)["modified"], ["x.txt"])

    def test_snapshot_must_be_regular_file_not_symlink_or_directory(self):
        self.write("a.txt", "a")
        os.mkdir(self.snap)
        rc, out, _ = self.check()
        self.assertEqual((rc, self.json_of(out)["error"]), (2, "snapshot_not_regular"))
        os.rmdir(self.snap)
        if os.name == "nt":
            self.skipTest("symlink creation may be unavailable")
        os.symlink(os.path.join(self.target, "a.txt"), self.snap)
        rc, out, _ = self.check()
        self.assertEqual(rc, 2)
        self.assertEqual(self.json_of(out)["error"], "snapshot_not_regular")

    def test_missing_target_or_snapshot_is_exit_2(self):
        rc, out, _ = self.capture(target=os.path.join(self.temp, "absent"), snap=os.path.join(self.temp, "s.json"))
        self.assertEqual((rc, self.json_of(out)["error"]), (2, "target_missing"))
        self.write("a.txt", "a")
        rc, out, _ = self.capture(target=os.path.join(self.target, "a.txt"), snap=self.snap)
        self.assertEqual((rc, self.json_of(out)["error"]), (2, "target_not_directory"))
        rc, out, _ = self.check(snap=os.path.join(self.temp, "nope.json"))
        self.assertEqual((rc, self.json_of(out)["error"]), (2, "snapshot_missing"))

    def test_usage_errors_have_exit_2_and_no_traceback(self):
        for argv in ([], ["capture"], ["check"], ["capture", "a"], ["capture", "a", "b", "c"], ["wat"], ["--help"]):
            rc, out, err = run(*argv)
            self.assertEqual(rc, 2, argv)
            self.assertEqual(err, b"")
            doc = self.json_of(out)
            self.assertFalse(doc["ok"])
            self.assertEqual(doc["command"], "usage" if argv[:1] not in (["capture"], ["check"]) else argv[0])
            self.assertEqual(doc["error"], "usage")

    def test_relative_paths_and_cwd_independent_invocation(self):
        self.write("sub/a.txt", "a")
        rc, out, err = run("capture", "target", "snap.json", cwd=self.temp)
        self.assertEqual((rc, err), (0, b""), out)
        self.assertTrue(os.path.isfile(os.path.join(self.temp, "snap.json")))
        # No files were written inside target by capture.
        self.write("sub/a.txt", "b")
        rc, out, _ = run("check", "target", "snap.json", cwd=self.temp)
        self.assertEqual(rc, 1)
        self.assertEqual(self.json_of(out)["modified"], ["sub/a.txt"])

    def test_capture_does_not_change_target_and_returns_no_file_content(self):
        self.write("secret.txt", "TOP_SECRET_SENTINEL")
        self.write("directory/.hidden/secret.bin", "ANOTHER_SENTINEL")
        rc, out, _ = self.capture()
        self.assertEqual(rc, 0)
        self.assertNotIn(b"TOP_SECRET_SENTINEL", out)
        raw = self.read_bytes(self.snap)
        self.assertNotIn(b"TOP_SECRET_SENTINEL", raw)
        self.assertNotIn(b"ANOTHER_SENTINEL", raw)
        self.assertNotIn(b"secret", out)
        self.assertEqual(self.check()[0], 0)

    def test_empty_directory_captures_and_checks(self):
        rc, out, _ = self.capture()
        self.assertEqual(rc, 0)
        self.assertEqual(self.json_of(out)["entries"], 0)
        self.assertEqual(self.check()[0], 0)
        self.write("new.txt", "new")
        rc, out, _ = self.check()
        self.assertEqual(rc, 1)
        self.assertEqual(self.json_of(out)["added"], ["new.txt"])

    def test_noise_files_in_snapshot_parent_are_ignored_and_parent_created(self):
        self.write("a.txt", "a")
        snap = os.path.join(self.temp, "new", "deep", "snap.json")
        self.assertEqual(self.capture(snap=snap)[0], 0)
        self.assertEqual(self.check(snap=snap)[0], 0)
        self.assertEqual(os.listdir(self.target), ["a.txt"])

    def test_git_metadata_is_excluded_in_nested_directories(self):
        self.write("a/.git/HEAD", "ignored")
        self.write("a/b/.git", "ignored-file")
        self.write("a/b/real.txt", "real")
        self.assertEqual(self.capture()[0], 0)
        with open(self.snap, "r", encoding="utf-8") as fh:
            self.assertEqual(set(json.load(fh)["entries"]), {"a/b/real.txt"})
        os.unlink(os.path.join(self.target, "a", "b", ".git"))
        self.assertEqual(self.check()[0], 0)

    def test_reparse_directory_is_recorded_not_traversed(self):
        if os.name != "nt":
            self.skipTest("Windows junction test")
        outside = os.path.join(self.temp, "outside")
        os.mkdir(outside)
        with open(os.path.join(outside, "secret.txt"), "w", encoding="utf-8") as fh:
            fh.write("SENTINEL outside target")
        junction = os.path.join(self.target, "linked-dir")
        made = subprocess.run(
            ["cmd.exe", "/d", "/c", "mklink", "/J", junction, outside],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        if made.returncode != 0:
            self.skipTest("cannot create junction")
        self.write("real.txt", "real")
        rc, out, err = self.capture()
        self.assertEqual((rc, err), (0, b""), out)
        doc = self.json_of(out)
        self.assertEqual(doc["links"], 1)
        self.assertEqual(doc["entries"], 2)
        raw = self.read_bytes(self.snap)
        self.assertNotIn(b"SENTINEL", raw)
        self.assertNotIn(b"secret.txt", raw)
        self.assertEqual(self.check()[0], 0)
        # Retargeting without touching target contents changes the link record only.
        os.rmdir(junction)
        made = subprocess.run(
            ["cmd.exe", "/d", "/c", "mklink", "/J", junction, self.target],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.assertEqual(made.returncode, 0)
        rc, out, _ = self.check()
        self.assertEqual(rc, 1, out)
        self.assertEqual(self.json_of(out)["modified"], ["linked-dir"])
        self.assertEqual(self.json_of(out)["added"], [])

    @unittest.skipUnless(os.name == "nt", "Windows locked-file test")
    def test_unreadable_file_and_directory_are_not_silently_skipped(self):
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateFileW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
            ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        ]
        kernel32.CreateFileW.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

        self.write("locked.bin", "cannot read me")
        self.assertEqual(self.capture()[0], 0)
        path = os.path.join(self.target, "locked.bin")
        handle = kernel32.CreateFileW(path, 0x80000000, 0, None, 3, 0x80, None)
        self.assertNotEqual(handle, wintypes.HANDLE(-1).value)
        try:
            rc, out, err = self.check()
            self.assertEqual(rc, 2, out)
            self.assertEqual(err, b"")
            doc = self.json_of(out)
            self.assertEqual(doc["error"], "unreadable_entry")
            self.assertEqual(doc["path"], "locked.bin")
        finally:
            kernel32.CloseHandle(handle)
        self.assertEqual(self.check()[0], 0)
        self.write("locked.bin", "modified after unlock")
        self.assertEqual(self.check()[0], 1)

    @unittest.skipUnless(os.name == "nt", "Windows locked-directory test")
    def test_locked_directory_enumeration_failure_is_exit_2(self):
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateFileW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
            ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        ]
        kernel32.CreateFileW.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

        self.write("sub/a.txt", "a")
        path = os.path.join(self.target, "sub")
        # GENERIC_READ only; share mode 0 denies directory enumeration.
        handle = kernel32.CreateFileW(path, 0x80000000, 0, None, 3, 0x02000000, None)
        if handle == wintypes.HANDLE(-1).value:
            self.skipTest("could not lock directory")
        try:
            rc, out, _ = self.capture(snap=os.path.join(self.temp, "s2.json"))
            self.assertEqual(rc, 2, out)
            self.assertEqual(self.json_of(out)["error"], "unreadable_entry")
        finally:
            kernel32.CloseHandle(handle)

    def test_vertical_bar_and_colon_names_are_rejected_in_windows_snapshot(self):
        if os.name != "nt":
            self.skipTest("Windows path validity")
        self.write("a.txt", "a")
        raw = (
            '{"format":"dsh-supervisor-baseline","version":1,"algorithm":"sha256",'
            '"entries":{"x:stream":{"kind":"link","sha256":"' + "0" * 64 + '"}}}'
        )
        with open(self.snap, "w", encoding="utf-8") as fh:
            fh.write(raw)
        rc, out, _ = self.check()
        self.assertEqual(rc, 2)
        self.assertEqual(self.json_of(out)["error"], "snapshot_invalid")

    def test_cli_run_does_not_write_bytecode_cache_or_touch_scripts(self):
        self.write("a.txt", "a")
        scripts_dir = os.path.dirname(SCRIPT)
        evals_dir = os.path.dirname(os.path.abspath(__file__))

        def listing(root):
            return sorted(
                os.path.relpath(os.path.join(base, name), root)
                for base, dirs, files in os.walk(root)
                for name in dirs + files
            )

        before_scripts = listing(scripts_dir)
        before_evals = listing(evals_dir)
        rc, _, err = self.capture()
        self.assertEqual((rc, err), (0, b""), err)
        self.assertEqual(self.check()[0], 0)
        self.assertEqual(listing(scripts_dir), before_scripts)
        self.assertEqual(listing(evals_dir), before_evals)

    def test_unicode_and_windows_hidden_attribute_paths_are_hashed(self):
        unicode_rel = "目录/文件-α.txt"
        self.write(unicode_rel, "unicode")
        hidden_path = self.write("hidden_attr.txt", "hidden")
        if os.name == "nt":
            import ctypes

            self.assertTrue(ctypes.windll.kernel32.SetFileAttributesW(hidden_path, 0x02))
        rc, out, err = self.capture()
        self.assertEqual((rc, err), (0, b""), out)
        out.decode("ascii")  # ensure_ascii keeps stdout content-free of encoding surprises
        self.assertEqual(self.json_of(out)["entries"], 2)
        with open(self.snap, "r", encoding="utf-8") as fh:
            self.assertEqual(set(json.load(fh)["entries"]), {unicode_rel, "hidden_attr.txt"})
        self.write(unicode_rel, "changed")
        if os.name == "nt":
            # CPython refuses to open an existing hidden file for writing.
            import ctypes

            self.assertTrue(ctypes.windll.kernel32.SetFileAttributesW(hidden_path, 0x80))
        self.write("hidden_attr.txt", "changed too")
        if os.name == "nt":
            self.assertTrue(ctypes.windll.kernel32.SetFileAttributesW(hidden_path, 0x02))
        rc, out, _ = self.check()
        self.assertEqual(rc, 1)
        out.decode("ascii")
        self.assertEqual(self.json_of(out)["modified"], ["hidden_attr.txt", unicode_rel])


if __name__ == "__main__":
    unittest.main()

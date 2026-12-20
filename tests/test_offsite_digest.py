"""Completed archives avoid repeated disk scans; changed files are rehashed."""

import hashlib
import os
import runpy
from pathlib import Path

local_digest = runpy.run_path(str(Path("scripts/offsite-backup.py")))["local_digest"]


def test_unchanged_verified_archive_does_not_read_payload(tmp_path, monkeypatch):
    path = tmp_path / "archive"
    path.write_bytes(b"immutable")
    known = {
        "sha256": hashlib.sha256(b"immutable").hexdigest(),
        "bytes": path.stat().st_size,
        "local_mtime_ns": path.stat().st_mtime_ns,
    }

    def fail_read(*args, **kwargs):
        raise AssertionError("Unnecessary full archive scan")

    monkeypatch.setattr(hashlib, "file_digest", fail_read)
    assert local_digest(path, known) == known["sha256"]


def test_changed_archive_is_rehashed_even_if_size_matches(tmp_path):
    path = tmp_path / "archive"
    path.write_bytes(b"old")
    stat = path.stat()
    known = {
        "sha256": hashlib.sha256(b"old").hexdigest(),
        "bytes": stat.st_size,
        "local_mtime_ns": stat.st_mtime_ns,
    }
    path.write_bytes(b"new")
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
    assert local_digest(path, known) == hashlib.sha256(b"new").hexdigest()


def test_old_receipt_without_file_fingerprint_is_rehashed(tmp_path):
    path = tmp_path / "archive"
    path.write_bytes(b"new")
    assert (
        local_digest(path, {"sha256": "0" * 64, "bytes": 3}) == hashlib.sha256(b"new").hexdigest()
    )

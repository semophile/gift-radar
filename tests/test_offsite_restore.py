"""Evicted cache WAL remains recoverable from a checksum-verified pinned offsite copy."""

import gzip
import hashlib
import json
import runpy
from pathlib import Path
from types import SimpleNamespace

import pytest


def setup(tmp_path, monkeypatch):
    ns = runpy.run_path(str(Path("scripts/restore-wal-check.py")))
    g = ns["main"].__globals__
    g["ROOT"] = tmp_path
    runtime = tmp_path / ".local-runtime"
    runtime.mkdir()
    name = "000000010000000000000001"
    data = gzip.compress(b"WAL synthetic")
    ledger = {
        "files": {
            "wal/" + name + ".gz": {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        }
    }
    (runtime / "offsite-wal-receipt.json").write_text(json.dumps(ledger))
    calls = []

    def remote(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=0, stdout=data)

    monkeypatch.setattr(g["subprocess"], "run", remote)
    return ns, g, name, data, calls


def test_missing_cache_fetch_checks_hash_and_only_writes_isolated_clone(tmp_path, monkeypatch):
    ns, g, name, data, calls = setup(tmp_path, monkeypatch)
    target = tmp_path / ".local-runtime/recovery-check/test/pg_wal" / name
    target.parent.mkdir(parents=True)
    monkeypatch.setattr(g["sys"], "argv", ["restore", name, str(target)])
    assert ns["main"]() == 0
    assert target.read_bytes() == b"WAL synthetic"
    assert "StrictHostKeyChecking=yes" in calls[0]
    assert calls[0][-1].startswith("cat /var/lib/gift-radar-windows-backup/wal/")


def test_production_path_and_invalid_name_never_fetch(tmp_path, monkeypatch):
    ns, g, name, data, calls = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(
        g["sys"], "argv", ["restore", name, str(tmp_path / "production/pg_wal" / name)]
    )
    assert ns["main"]() == 1
    with pytest.raises(ValueError, match="UNSAFE"):
        ns["remote_archive"]("../escape")
    assert calls == []


def test_corrupt_remote_wal_is_rejected(tmp_path, monkeypatch):
    ns, g, name, data, calls = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(
        g["subprocess"], "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout=b"corrupt")
    )
    with pytest.raises(ValueError, match="HASH_MISMATCH"):
        ns["remote_archive"](name)


def test_complete_archive_replaces_partial_streamed_segment(tmp_path, monkeypatch):
    ns, g, name, data, calls = setup(tmp_path, monkeypatch)
    folder = tmp_path / ".local-runtime/recovery-check/test/pg_wal"
    folder.mkdir(parents=True)
    (folder / name).write_bytes(b"partial streamed WAL")
    archive = tmp_path / ".local-runtime/wal-archive"
    archive.mkdir()
    (archive / (name + ".gz")).write_bytes(data)
    target = folder / "RECOVERYXLOG"
    monkeypatch.setattr(g["sys"], "argv", ["restore", name, str(target)])
    assert ns["main"]() == 0
    assert target.read_bytes() == b"WAL synthetic"
    assert calls == []


def test_broken_archive_does_not_publish_partial_restoration(tmp_path, monkeypatch):
    ns, g, name, data, calls = setup(tmp_path, monkeypatch)
    archive = tmp_path / ".local-runtime/wal-archive"
    archive.mkdir()
    (archive / (name + ".gz")).write_bytes(data[:-8])
    target = tmp_path / ".local-runtime/recovery-check/test/pg_wal/RECOVERYXLOG"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"existing")
    monkeypatch.setattr(g["sys"], "argv", ["restore", name, str(target)])
    with pytest.raises(EOFError):
        ns["main"]()
    assert target.read_bytes() == b"existing"
    assert not target.with_name(target.name + ".restore-partial").exists()

"""Retention never trusts a receipt alone or deletes source WAL/backups."""

import hashlib
import os
from datetime import UTC, datetime, timedelta

import pytest

from app.backup_safety import GIB, disk_status, evict_verified, wal_candidates


def fixture(tmp_path):
    folder = tmp_path / ".local-runtime" / "wal-archive"
    folder.mkdir(parents=True)
    p = folder / "000000010000000100000001.gz"
    p.write_bytes(b"compressed WAL synthetic")
    stamp = (datetime.now(UTC) - timedelta(days=2)).timestamp()
    os.utime(p, (stamp, stamp))
    stat = p.stat()
    row = {
        "bytes": stat.st_size,
        "local_mtime_ns": stat.st_mtime_ns,
        "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
    }
    return folder, p, {"wal/" + p.name: row}


def test_disk_thresholds():
    assert disk_status(9 * GIB) == "CRITICAL"
    assert disk_status(20 * GIB) == "WARNING"
    assert disk_status(50 * GIB) == "OK"


def test_receipt_alone_cannot_delete_and_anchor_required(tmp_path):
    folder, p, ledger = fixture(tmp_path)
    rows = wal_candidates(folder, ledger, datetime.now(UTC), GIB)
    assert len(rows) == 1
    with pytest.raises(ValueError, match="ANCHOR"):
        evict_verified(folder, rows, {p.name: rows[0]["sha256"]}, False)
    assert p.exists()
    assert evict_verified(folder, rows, {}, True) == 0
    assert p.exists()


def test_remote_and_local_hashes_allow_only_exact_old_cache(tmp_path):
    folder, p, ledger = fixture(tmp_path)
    rows = wal_candidates(folder, ledger, datetime.now(UTC), GIB)
    backup = folder.parent / "physical-backups"
    backup.mkdir()
    saved = backup / "base.tar.zst"
    saved.write_bytes(b"backup")
    source = folder.parent / "pg"
    source.mkdir()
    raw = source / "wal"
    raw.write_bytes(b"production")
    assert evict_verified(folder, rows, {p.name: rows[0]["sha256"]}, True) == rows[0]["bytes"]
    assert saved.read_bytes() == b"backup" and raw.read_bytes() == b"production"


def test_changed_file_or_wrong_hash_is_never_removed(tmp_path):
    folder, p, ledger = fixture(tmp_path)
    rows = wal_candidates(folder, ledger, datetime.now(UTC), GIB)
    p.write_bytes(b"changed")
    assert evict_verified(folder, rows, {p.name: rows[0]["sha256"]}, True) == 0
    assert p.exists()
    assert wal_candidates(folder, ledger, datetime.now(UTC), GIB) == []


def test_fresh_unknown_history_files_and_budget_are_protected(tmp_path):
    folder, p, ledger = fixture(tmp_path)
    assert wal_candidates(folder, ledger, datetime.now(UTC), 1) == []
    os.utime(p, None)
    ledger["wal/" + p.name]["local_mtime_ns"] = p.stat().st_mtime_ns
    assert wal_candidates(folder, ledger, datetime.now(UTC), GIB) == []
    for name in ["00000001.history.gz", "unsafe.gz", "000000010000000100000002.gz"]:
        (folder / name).write_bytes(b"keep")
    assert wal_candidates(folder, ledger, datetime.now(UTC), GIB) == []


def test_no_parent_escape_or_source_directory(tmp_path):
    folder, p, ledger = fixture(tmp_path)
    rows = wal_candidates(folder, ledger, datetime.now(UTC), GIB)
    with pytest.raises(ValueError, match="ROOT"):
        evict_verified(folder.parent, rows, {}, True)
    with pytest.raises(ValueError, match="NAME"):
        evict_verified(folder, [{"name": "../secret"}], {}, True)


def test_wal_chain_retention_preserves_new_base_old_drill_and_other_timelines():
    from app.backup_safety import obsolete_wal, wal_segment

    assert wal_segment("1/02000000") == 258
    ranges = [(1, 100, 110), (1, 200, 205)]

    def name(segment):
        return f"00000001{segment // 256:08X}{segment % 256:08X}.gz"

    assert obsolete_wal(name(150), 1, 200, ranges)
    assert not obsolete_wal(name(105), 1, 200, ranges)
    assert not obsolete_wal(name(200), 1, 200, ranges)
    assert not obsolete_wal(name(300), 1, 200, ranges)
    assert not obsolete_wal("000000020000000000000050.gz", 1, 200, ranges)
    assert not obsolete_wal("00000001.history.gz", 1, 200, ranges)

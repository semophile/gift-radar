"""Failed drills cannot retain a large stopped clone or remove live data."""

import json
import runpy

import pytest


def setup(tmp_path):
    ns = runpy.run_path("scripts/verify-physical-backup.py")
    ns["cleanup_failed_drill"].__globals__["ROOT"] = tmp_path
    stamp = "20261020T044716Z"
    source = tmp_path / ".local-runtime/physical-backups" / stamp
    source.mkdir(parents=True)
    (source / "COMPLETE.json").write_text("{}")
    (source / "base.tar.zst").write_bytes(b"retained backup")
    target = tmp_path / ".local-runtime/recovery-check" / stamp
    target.mkdir(parents=True)
    (target / "derived.data").write_bytes(b"derived")
    return ns["cleanup_failed_drill"], stamp, source, target


def test_failed_stopped_clone_removed_source_and_logs_preserved(tmp_path):
    cleanup, stamp, source, target = setup(tmp_path)
    log = target.with_suffix(".log")
    log.write_text("failure proof")
    cleanup(stamp)
    assert not target.exists()
    assert (source / "base.tar.zst").read_bytes() == b"retained backup"
    assert log.read_text() == "failure proof"
    assert json.loads((source / "RESTORE-FAILED.json").read_text())["automatic_retry"] is False


def test_active_clone_not_deleted(tmp_path):
    cleanup, stamp, source, target = setup(tmp_path)
    (target / "postmaster.pid").write_text("1234")
    with pytest.raises(RuntimeError, match="REFUSED"):
        cleanup(stamp)
    assert target.exists()


def test_missing_complete_backup_never_licenses_clone_cleanup(tmp_path):
    cleanup, stamp, source, target = setup(tmp_path)
    (source / "COMPLETE.json").unlink()
    cleanup(stamp)
    assert target.exists()

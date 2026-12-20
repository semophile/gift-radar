"""Physical retention requires two newer restored copies at the offsite destination."""

import hashlib
import json
import runpy
from datetime import UTC, datetime
from pathlib import Path

import pytest


def module(tmp_path):
    state = tmp_path / ".local-runtime"
    (state / "physical-backups").mkdir(parents=True)
    # run_path returns a namespace; functions retain their original global dictionary.
    ns = runpy.run_path(str(Path("scripts/backup-maintenance.py")))
    ns["retire_old_physical"].__globals__["RUNTIME"] = state
    return ns, state


def populate(state, count):
    ledger = {"files": {}}
    for i in range(count):
        folder = state / "physical-backups" / f"202610{16 + i:02}T000000Z"
        folder.mkdir()
        raw = b"WAL" + bytes([i])
        (folder / "pg_wal.tar").write_bytes(raw)
        contents = {
            "base.tar.zst": b"base" + bytes([i]),
            "pg_wal.tar.gz": b"compressed" + bytes([i]),
            "backup_manifest": b"manifest",
            "RESTORE-VERIFIED.json": json.dumps(
                {
                    "manifest_verified": True,
                    "wal_replay_verified": True,
                    "verified_epoch": datetime.now(UTC).timestamp(),
                }
            ).encode(),
            "COMPLETE.json": json.dumps(
                {"files": {"pg_wal.tar": {"sha256": hashlib.sha256(raw).hexdigest()}}}
            ).encode(),
        }
        for name, data in contents.items():
            (folder / name).write_bytes(data)
            ledger["files"]["physical/" + folder.name + "/" + name] = {
                "sha256": hashlib.sha256(data).hexdigest()
            }
    (state / "offsite-receipt.json").write_text(json.dumps(ledger))
    return ledger


def test_no_retirement_when_only_two_physical_bases(tmp_path):
    ns, state = module(tmp_path)
    populate(state, 2)
    ns["retire_old_physical"].__globals__["ssh"] = lambda *a, **k: pytest.fail("unneeded SSH")
    assert ns["retire_old_physical"]() == 0
    assert len(list(state.glob("physical-backups/*/base.tar.zst"))) == 2


def test_unuploaded_new_base_never_allows_old_delete(tmp_path):
    ns, state = module(tmp_path)
    ledger = populate(state, 3)
    del ledger["files"]["physical/20261018T000000Z/base.tar.zst"]
    (state / "offsite-receipt.json").write_text(json.dumps(ledger))
    ns["retire_old_physical"].__globals__["ssh"] = lambda *a, **k: pytest.fail(
        "must fail before remote deletion"
    )
    with pytest.raises(RuntimeError, match="OFFSITE_PENDING"):
        ns["retire_old_physical"]()
    assert len(list(state.glob("physical-backups/*/base.tar.zst"))) == 3


def test_only_oldest_of_three_verified_bases_retires(tmp_path):
    ns, state = module(tmp_path)
    populate(state, 3)

    def remote(code, body):
        data = json.loads(body)
        assert len(data["expected"]) == 15
        assert len(data["old"]) == 5
        assert all("/20261016T000000Z/" in name for name in data["old"])
        assert not any(
            "/20261017T000000Z/" in name or "/20261018T000000Z/" in name for name in data["old"]
        )
        return {"removed_bytes": 123}

    ns["retire_old_physical"].__globals__["ssh"] = remote
    assert ns["retire_old_physical"]() == 123
    old = state / "physical-backups/20261016T000000Z"
    assert (old / "RETIRED.json").exists()
    assert not (old / "base.tar.zst").exists()
    assert not (old / "pg_wal.tar").exists()
    assert (old / "RESTORE-VERIFIED.json").exists()  # historical proof remains unchanged
    assert len(list(state.glob("physical-backups/*/base.tar.zst"))) == 2
    receipt = json.loads((state / "offsite-receipt.json").read_text())
    assert len(receipt["retired_files"]) == 5


def test_old_recovery_anchor_cannot_advance_wal_retention(tmp_path):
    ns, state = module(tmp_path)
    populate(state, 1)
    folder = state / "physical-backups/20261016T000000Z"
    (folder / "RESTORE-VERIFIED.json").write_text(json.dumps({"verified_epoch": 0}))
    ns["retire_obsolete_wal"].__globals__["anchor"] = lambda: {
        "physical/20261016T000000Z/base.tar.zst": "hash"
    }
    ns["retire_obsolete_wal"].__globals__["ssh"] = lambda *a, **k: pytest.fail(
        "stale anchor cannot delete"
    )
    assert ns["retire_obsolete_wal"]() == {"status": "NEW_BASE_REQUIRED"}


def test_local_retention_preserves_unique_historical_visual_assets(tmp_path):
    ns, state = module(tmp_path)
    folder = state / "backups"
    folder.mkdir()
    for day in range(16, 20):
        stem = f"202610{day}T000000Z"
        dump = folder / (stem + ".dump")
        dump.write_bytes(b"dump")
        (folder / (stem + "-visual.tar.gz")).write_bytes(b"images")
        receipt = {
            "sha256": hashlib.sha256(b"dump").hexdigest(),
            "archive_readable": True,
            "visual_archive_sha256": hashlib.sha256(b"images").hexdigest(),
            "visual_hashes": {"image": "unique-old" if day == 16 else "current"},
        }
        (folder / (stem + ".json")).write_text(json.dumps(receipt))
    g = ns["retire_old_local_logicals"].__globals__
    g["anchor"] = lambda: {"physical/proof": "hash"}
    g["ssh"] = lambda *a, **k: {"verified": True}
    assert ns["retire_old_local_logicals"]() == 0
    assert len(list(folder.glob("*.dump"))) == 4


def test_remote_logical_retention_does_not_drop_unique_visual_assets(tmp_path):
    ns, state = module(tmp_path)
    folder = state / "backups"
    folder.mkdir()
    ledger = {"files": {}}
    for day in (16, 17):
        stem = f"202610{day}T000000Z"
        metadata = {"visual_hashes": {"image": "old-unique" if day == 16 else "new"}}
        (folder / (stem + ".json")).write_text(json.dumps(metadata))
        for ext in (".dump", ".json", "-visual.tar.gz"):
            ledger["files"]["backups/" + stem + ext] = {"sha256": "hash"}
    (state / "offsite-receipt.json").write_text(json.dumps(ledger))
    ns["retire_remote_logicals"].__globals__["ssh"] = lambda *a, **k: pytest.fail(
        "unique visual set cannot retire"
    )
    assert ns["retire_remote_logicals"]() == 0
    assert json.loads((state / "offsite-receipt.json").read_text()) == ledger


def test_new_physical_base_reserves_offsite_capacity_for_itself(tmp_path):
    ns = runpy.run_path(str(Path("scripts/offsite-backup.py")))
    state = tmp_path / ".local-runtime"
    folder = state / "physical-backups/20261020T000000Z"
    folder.mkdir(parents=True)
    assert ns["physical_priority"](state) is False
    (folder / "base.tar.zst").write_bytes(b"in-progress")
    assert ns["physical_priority"](state) is True
    (folder / "COMPLETE.json").write_text(json.dumps({"files": {}}))
    assert ns["physical_priority"](state) is True  # no real recovery proof, no offsite hashes


def test_upload_scope_skips_superseded_wal_but_keeps_tested_points(tmp_path):
    from app.backup_safety import obsolete_wal

    ns = runpy.run_path(str(Path("scripts/offsite-backup.py")))
    state = tmp_path / ".local-runtime"
    for stamp, first, last in [
        ("20261016T000000Z", "0/1000000", "0/3000000"),
        ("20261020T000000Z", "0/A000000", "0/C000000"),
    ]:
        folder = state / "physical-backups" / stamp
        folder.mkdir(parents=True)
        (folder / "backup_manifest").write_text(
            json.dumps({"WAL-Ranges": [{"Timeline": 1, "Start-LSN": first}]})
        )
        (folder / "RESTORE-VERIFIED.json").write_text(
            json.dumps({"manifest_verified": True, "wal_replay_verified": True, "target_lsn": last})
        )
    scope = ns["wal_scope"](state)
    assert obsolete_wal("000000010000000000000005.gz", *scope) is True
    assert obsolete_wal("000000010000000000000002.gz", *scope) is False
    assert obsolete_wal("00000001000000000000000B.gz", *scope) is False

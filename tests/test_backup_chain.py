"""A copied dump or non-contiguous WAL must never count as verified offsite PITR."""

import hashlib
import json
import runpy
from pathlib import Path

checks = runpy.run_path(str(Path("scripts/verify-offsite-chain.py")))["checks"]


def test_offsite_chain_requires_exact_physical_hashes_and_all_wal(tmp_path):
    folder = tmp_path / "synthetic"
    folder.mkdir()
    files = {
        name: {"sha256": name} for name in ["base.tar.zst", "pg_wal.tar.gz", "backup_manifest"]
    }
    (folder / "COMPLETE.json").write_text(json.dumps({"files": files}))
    (folder / "RESTORE-VERIFIED.json").write_text(
        json.dumps(
            {"manifest_verified": True, "wal_replay_verified": True, "target_lsn": "0/3000010"}
        )
    )
    (folder / "backup_manifest").write_text(
        json.dumps({"WAL-Ranges": [{"Start-LSN": "0/1000010", "Timeline": 1}]})
    )
    bulk = {"physical/synthetic/" + name: value for name, value in files.items()}
    for name in ["COMPLETE.json", "RESTORE-VERIFIED.json"]:
        bulk["physical/synthetic/" + name] = {
            "sha256": hashlib.sha256((folder / name).read_bytes()).hexdigest()
        }
    wal = {
        f"wal/0000000100000000{i:08X}.gz": {"sha256": "0" * 64, "bytes": 128} for i in range(1, 4)
    }
    assert checks(folder, bulk, wal)["state"] == "LOCAL_RECOVERY_AND_OFFSITE_CHAIN_VERIFIED"
    missing_middle = dict(wal)
    del missing_middle["wal/000000010000000000000002.gz"]
    assert not checks(folder, bulk, missing_middle)["offsite_required_wal_verified"]
    assert checks(folder, bulk, missing_middle)["state"] == "OFFSITE_BASE_VERIFIED_PITR_WAL_PENDING"
    assert checks(folder, bulk, missing_middle)["offsite_standalone_base_files_verified"] is True
    assert checks(folder, bulk, missing_middle)["offsite_tested_target_lsn_verified"] is False
    bulk["physical/synthetic/base.tar.zst"] = {"sha256": "wrong"}
    assert checks(folder, bulk, wal)["state"].endswith("PENDING")
    proof = json.loads((folder / "RESTORE-VERIFIED.json").read_text())
    proof["manifest_verified"] = False
    (folder / "RESTORE-VERIFIED.json").write_text(json.dumps(proof))
    assert checks(folder, bulk, wal)["state"] == "LOCAL_RECOVERY_NOT_VERIFIED"

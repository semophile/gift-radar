"""DB-free verification of the completed local drill against remote hash receipts."""

import hashlib
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def checks(folder: Path, bulk: dict, wal: dict) -> dict:
    complete = json.loads((folder / "COMPLETE.json").read_text())
    drill = json.loads((folder / "RESTORE-VERIFIED.json").read_text())
    manifest = json.loads((folder / "backup_manifest").read_text())
    required = {
        name: complete["files"][name]["sha256"]
        for name in ["base.tar.zst", "pg_wal.tar.gz", "backup_manifest"]
    }
    for name in ["COMPLETE.json", "RESTORE-VERIFIED.json"]:
        required[name] = hashlib.file_digest((folder / name).open("rb"), "sha256").hexdigest()
    physical = {
        name: bulk.get("physical/" + folder.name + "/" + name, {}).get("sha256") == digest
        for name, digest in required.items()
    }

    def segment(value):
        a, b = value.split("/")
        return ((int(a, 16) << 32) + int(b, 16)) // 16777216

    start = manifest["WAL-Ranges"][0]
    first, last = segment(start["Start-LSN"]), segment(drill["target_lsn"])
    if last < first:
        raise ValueError("Recovery target precedes base backup")
    names = [
        f"wal/{start['Timeline']:08X}{i // 256:08X}{i % 256:08X}.gz" for i in range(first, last + 1)
    ]
    wal_ok = all(
        re.fullmatch(r"[0-9a-f]{64}", str(wal.get(name, {}).get("sha256", "")))
        and wal.get(name, {}).get("bytes", 0) > 0
        for name in names
    )
    local = drill.get("manifest_verified") is True and drill.get("wal_replay_verified") is True
    return {
        "backup": folder.name,
        "local_recovery_verified": local,
        "tested_recovery_target_lsn": drill["target_lsn"],
        "restored_snapshots": drill.get("restored_snapshots"),
        "preflight_count_baseline_known": drill.get("baseline_snapshots") is not None,
        "physical_files": physical,
        "offsite_required_wal_verified": wal_ok,
        "offsite_standalone_base_files_verified": all(physical.values()),
        "offsite_tested_target_lsn_verified": wal_ok and all(physical.values()),
        "required_segments": len(names),
        "state": "LOCAL_RECOVERY_AND_OFFSITE_CHAIN_VERIFIED"
        if local and all(physical.values()) and wal_ok
        else "OFFSITE_BASE_VERIFIED_PITR_WAL_PENDING"
        if local and all(physical.values())
        else "LOCAL_WAL_RECOVERY_VERIFIED_OFFSITE_PHYSICAL_COPY_PENDING"
        if local
        else "LOCAL_RECOVERY_NOT_VERIFIED",
    }


def main():
    runtime = ROOT / ".local-runtime"
    proofs = sorted((runtime / "physical-backups").glob("*/RESTORE-VERIFIED.json"))
    if not proofs:
        return  # Never override the running initial local recovery drill.
    ledgers = []
    for name in ["offsite-receipt.json", "offsite-wal-receipt.json"]:
        path = runtime / name
        ledgers.append(json.loads(path.read_text()).get("files", {}) if path.exists() else {})
    result = checks(proofs[-1].parent, *ledgers)
    from datetime import UTC, datetime

    result["checked_at"] = datetime.now(UTC).isoformat()
    target = ROOT / "docs" / "evidence" / "backup-protection-2026-10-16.json"
    temporary = target.with_name(target.name + "." + str(os.getpid()) + ".partial")
    temporary.write_text(json.dumps(result, indent=2))
    temporary.replace(target)
    print(result["state"])


if __name__ == "__main__":
    try:
        main()
    except Exception:
        print("OFFSITE_CHAIN_CHECK_FAILED", file=sys.stderr)
        sys.exit(1)

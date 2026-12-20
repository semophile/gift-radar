"""Pinned offsite verification, local WAL cache retention and disk status. No DB writes."""

import argparse
import gzip
import hashlib
import json
import os
import re
import runpy
import shlex
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.backup_safety import (  # noqa:E402  # noqa: E402
    GIB,
    disk_status,
    evict_verified,
    obsolete_wal,
    wal_candidates,
    wal_segment,
)

RUNTIME = ROOT / ".local-runtime"


def ssh(code, body=None, timeout=900):
    result = subprocess.run(
        [
            "ssh",
            "-i",
            str(RUNTIME / "vps-deploy/id_ed25519"),
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            "ConnectTimeout=10",
            "-o",
            "ServerAliveInterval=15",
            "-o",
            "ServerAliveCountMax=2",
            "root@VPS1_HOST",
            "python3 -c " + shlex.quote(code),
        ],
        input=body,
        capture_output=True,
        timeout=timeout,
    )
    if result.returncode:
        raise RuntimeError("OFFSITE_VERIFY_FAILED")
    return json.loads(result.stdout)


def anchor():
    ledger = json.loads((RUNTIME / "offsite-receipt.json").read_text()).get("files", {})
    for proof in sorted(
        (RUNTIME / "physical-backups").glob("*/RESTORE-VERIFIED.json"), reverse=True
    ):
        drill = json.loads(proof.read_text())
        if not (drill.get("manifest_verified") and drill.get("wal_replay_verified")):
            continue
        names = [
            "base.tar.zst",
            "pg_wal.tar.gz",
            "backup_manifest",
            "COMPLETE.json",
            "RESTORE-VERIFIED.json",
        ]
        expected = {}
        for name in names:
            p = proof.parent / name
            key = "physical/" + proof.parent.name + "/" + name
            if not p.is_file() or p.is_symlink():
                break
            with p.open("rb") as f:
                digest = hashlib.file_digest(f, "sha256").hexdigest()
            if ledger.get(key, {}).get("sha256") != digest:
                break
            expected[key] = digest
        if len(expected) == len(names):
            return expected
    raise RuntimeError("NO_VERIFIED_OFFSITE_PHYSICAL_ANCHOR")


def cleanup_wal_transport():
    """Discard stale partial transfers only when they equal a retained local prefix."""
    inspect = r"""import pathlib,json,re,time
root=pathlib.Path('/var/lib/gift-radar-windows-backup/wal')
rows=[]
for p in root.glob('*.partial'):
 if p.is_file() and not p.is_symlink() and re.fullmatch(r'[0-9A-F]{24}\.gz\.partial',p.name):
  st=p.stat()
  if st.st_mtime<time.time()-900:
   rows.append({'name':p.name,'bytes':st.st_size,'mtime_ns':st.st_mtime_ns})
print(json.dumps(rows[:1024]))
"""
    rows = ssh(inspect, timeout=60)
    expected = {}
    for row in rows:
        name = row["name"].removesuffix(".partial")
        p = RUNTIME / "wal-archive" / name
        if not p.is_file() or p.is_symlink() or p.stat().st_size < row["bytes"]:
            continue
        try:
            with gzip.open(p, "rb") as incoming:
                while incoming.read(1024 * 1024):
                    pass
        except (OSError, EOFError):
            continue
        with p.open("rb") as incoming:
            prefix = hashlib.sha256(incoming.read(row["bytes"])).hexdigest()
        expected[row["name"]] = {**row, "prefix_sha256": prefix}
    if not expected:
        return 0
    code = r"""import pathlib,json,hashlib,sys,re,time
root=pathlib.Path('/var/lib/gift-radar-windows-backup/wal').resolve();removed=0
for name,row in json.load(sys.stdin).items():
 assert re.fullmatch(r'[0-9A-F]{24}\.gz\.partial',name)
 p=root/name
 assert not p.is_symlink() and p.resolve().parent==root
 if not p.exists():continue
 st=p.stat()
 if (st.st_size!=row['bytes'] or st.st_mtime_ns!=row['mtime_ns']
     or st.st_mtime>time.time()-900):continue
 with p.open('rb') as incoming:digest=hashlib.file_digest(incoming,'sha256').hexdigest()
 if digest==row['prefix_sha256']:removed+=st.st_size;p.unlink()
print(json.dumps({'removed_bytes':removed}))
"""
    return ssh(code, json.dumps(expected).encode())["removed_bytes"]


def retire_remote_logicals():
    """Keep latest complete verified remote logical set; older sets stay local."""
    receipt_path = RUNTIME / "offsite-receipt.json"
    receipt = json.loads(receipt_path.read_text())
    files = receipt.get("files", {})
    stamps = sorted(
        {
            k.removeprefix("backups/").removesuffix(".dump")
            for k in files
            if k.startswith("backups/") and k.endswith(".dump")
        },
        reverse=True,
    )
    complete = []
    for stamp in stamps:
        if not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z", stamp):
            continue
        names = ["backups/" + stamp + ext for ext in [".dump", ".json", "-visual.tar.gz"]]
        if all(name in files for name in names):
            complete.append(names)
    if len(complete) < 2:
        return 0
    keep = complete[0]
    keeper_stamp = keep[0].split("/")[1].removesuffix(".dump")
    keeper_metadata = json.loads((RUNTIME / "backups" / (keeper_stamp + ".json")).read_text())
    if "visual_hashes" not in keeper_metadata:
        raise RuntimeError("VISUAL_KEEPER_COVERAGE_UNKNOWN")
    keeper_images = set(keeper_metadata["visual_hashes"].values())
    old = []
    for group in complete[1:]:
        stamp = group[0].split("/")[1].removesuffix(".dump")
        metadata = json.loads((RUNTIME / "backups" / (stamp + ".json")).read_text())
        if "visual_hashes" in metadata and set(metadata["visual_hashes"].values()) <= keeper_images:
            old.extend(group)
    if not old:
        return 0
    expected = {}
    for name in keep + old:
        path = RUNTIME / name
        if path.is_symlink() or not path.resolve().is_relative_to((RUNTIME / "backups").resolve()):
            raise RuntimeError("UNSAFE_LOGICAL_PATH")
        with path.open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
        if files[name]["sha256"] != digest:
            raise RuntimeError("LOCAL_LOGICAL_CHANGED")
        expected[name] = digest
    code = r"""import pathlib,hashlib,json,sys,re
root=pathlib.Path('/var/lib/gift-radar-windows-backup').resolve()
data=json.load(sys.stdin)
for name,digest in data['expected'].items():
 assert re.fullmatch(r'backups/[0-9]{8}T[0-9]{6}Z(?:\.dump|\.json|-visual\.tar\.gz)',name)
 p=root/name
 assert p.resolve().is_relative_to(root) and not p.is_symlink()
 if name in data['old'] and not p.exists():continue
 with p.open('rb') as f:assert hashlib.file_digest(f,'sha256').hexdigest()==digest
removed=0
for name in data['old']:
 assert name not in data['keep']
 p=root/name
 if p.exists():removed+=p.stat().st_size;p.unlink()
print(json.dumps({'removed_bytes':removed,'retired':data['old']}))
"""
    result = ssh(code, json.dumps({"expected": expected, "old": old, "keep": keep}).encode())
    retired = receipt.setdefault("retired_files", {})
    for name in result["retired"]:
        retired[name] = {
            **files.pop(name),
            "retired_at": datetime.now(UTC).isoformat(),
            "reason": "OLDER_LOGICAL_REPLACED_BY_VERIFIED_FULL_SET_LOCAL_ORIGINAL_RETAINED",
        }
    temporary = receipt_path.with_suffix(".partial")
    temporary.write_text(json.dumps(receipt, indent=2))
    temporary.replace(receipt_path)
    return result["removed_bytes"]


def retire_old_physical():
    """Retain two restored physical backups; newer ones must exist offsite first."""
    path = RUNTIME / "offsite-receipt.json"
    ledger = json.loads(path.read_text())
    files = ledger["files"]
    folders = [
        p.parent
        for p in sorted(
            (RUNTIME / "physical-backups").glob("*/RESTORE-VERIFIED.json"), reverse=True
        )
        if not (p.parent / "RETIRED.json").exists() and (p.parent / "base.tar.zst").exists()
    ]
    if len(folders) <= 2:
        return 0
    expected = {}
    old = []
    names = [
        "base.tar.zst",
        "pg_wal.tar.gz",
        "backup_manifest",
        "COMPLETE.json",
        "RESTORE-VERIFIED.json",
    ]
    for index, folder in enumerate(folders):
        if (
            folder.is_symlink()
            or folder.is_junction()
            or folder.resolve().parent != (RUNTIME / "physical-backups").resolve()
        ):
            raise RuntimeError("UNSAFE_PHYSICAL_DIRECTORY")
        if not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z", folder.name):
            raise RuntimeError("PHYSICAL_ID_INVALID")
        drill = json.loads((folder / "RESTORE-VERIFIED.json").read_text())
        if not (drill.get("manifest_verified") and drill.get("wal_replay_verified")):
            raise RuntimeError("PHYSICAL_DRILL_REQUIRED")
        for name in names:
            f = folder / name
            key = "physical/" + folder.name + "/" + name
            if f.is_symlink() or f.resolve().parent != folder.resolve():
                raise RuntimeError("UNSAFE_PHYSICAL_PATH")
            with f.open("rb") as incoming:
                digest = hashlib.file_digest(incoming, "sha256").hexdigest()
            known = files.get(key, {})
            if index >= 2 and not known:
                known = ledger.get("retired_files", {}).get(key, {})
            if known.get("sha256") != digest:
                raise RuntimeError("PHYSICAL_OFFSITE_PENDING")
            expected[key] = digest
            if index >= 2:
                old.append(key)
    code = """import pathlib,json,hashlib,sys
root=pathlib.Path('/var/lib/gift-radar-windows-backup').resolve();data=json.load(sys.stdin)
for name,digest in data['expected'].items():
 p=root/name
 assert p.resolve().is_relative_to(root) and not p.is_symlink()
 if name in data['old'] and not p.exists():continue
 with p.open('rb') as f:assert hashlib.file_digest(f,'sha256').hexdigest()==digest
removed=0
for name in data['old']:
 p=root/name
 if p.exists():removed+=p.stat().st_size;p.unlink()
print(json.dumps({'removed_bytes':removed}))
"""
    result = ssh(code, json.dumps({"expected": expected, "old": old}).encode())
    retired = ledger.setdefault("retired_files", {})
    for key in old:
        retired[key] = {
            **files.pop(key, retired.get(key, {})),
            "retired_at": datetime.now(UTC).isoformat(),
            "reason": "TWO_NEWER_RESTORED_OFFSITE_BASES",
        }
    tmp = path.with_suffix(".partial")
    tmp.write_text(json.dumps(ledger, indent=2))
    tmp.replace(path)
    for folder in folders[2:]:
        complete = json.loads((folder / "COMPLETE.json").read_text())
        raw = folder / "pg_wal.tar"
        if raw.exists():
            with raw.open("rb") as incoming:
                digest = hashlib.file_digest(incoming, "sha256").hexdigest()
            if complete.get("files", {}).get(raw.name, {}).get("sha256") != digest:
                raise RuntimeError("RAW_WAL_BACKUP_CHANGED")
            raw.unlink()
        for name in ["base.tar.zst", "pg_wal.tar.gz"]:
            f = folder / name
            if f.exists():
                f.unlink()
        (folder / "RETIRED.json").write_text(
            json.dumps(
                {
                    "at": datetime.now(UTC).isoformat(),
                    "superseded_by": [p.name for p in folders[:2]],
                }
            )
        )
    return result["removed_bytes"]


def retire_old_local_logicals():
    """Keep three full local logical sets; require a restored offsite base too."""
    folder = RUNTIME / "backups"
    dumps = sorted(folder.glob("????????T??????Z.dump"), reverse=True)
    if len(dumps) <= 3:
        return 0
    expected = anchor()
    verify = """import pathlib,hashlib,json,sys
root=pathlib.Path('/var/lib/gift-radar-windows-backup').resolve()
for name,digest in json.load(sys.stdin).items():
 p=root/name
 assert p.resolve().is_relative_to(root) and not p.is_symlink()
 with p.open('rb') as f:assert hashlib.file_digest(f,'sha256').hexdigest()==digest
print(json.dumps({'verified':True}))
"""
    if not ssh(verify, json.dumps(expected).encode()).get("verified"):
        raise RuntimeError("ANCHOR_UNVERIFIED")
    keeper_images = set()
    for dump in dumps[:3]:
        if dump.is_symlink() or dump.resolve().parent != folder.resolve():
            raise RuntimeError("UNSAFE_LOGICAL_KEEPER")
        receipt = json.loads(dump.with_suffix(".json").read_text())
        if "visual_hashes" not in receipt:
            raise RuntimeError("VISUAL_KEEPER_COVERAGE_UNKNOWN")
        keeper_images.update(receipt["visual_hashes"].values())
        with dump.open("rb") as incoming:
            digest = hashlib.file_digest(incoming, "sha256").hexdigest()
        if not receipt.get("archive_readable") or digest != receipt.get("sha256"):
            raise RuntimeError("LOGICAL_KEEPER_UNVERIFIED")
    removed = 0
    for dump in dumps[3:]:
        receipt = json.loads(dump.with_suffix(".json").read_text())
        if (
            "visual_hashes" not in receipt
            or not set(receipt["visual_hashes"].values()) <= keeper_images
        ):
            continue  # Preserve unique or unknown historical visual assets.
        for f, digest in [
            (dump, receipt["sha256"]),
            (dump.with_name(dump.stem + "-visual.tar.gz"), receipt["visual_archive_sha256"]),
        ]:
            if f.is_symlink() or f.resolve().parent != folder.resolve():
                raise RuntimeError("UNSAFE_LOGICAL_PATH")
            with f.open("rb") as incoming:
                actual = hashlib.file_digest(incoming, "sha256").hexdigest()
            if actual != digest:
                raise RuntimeError("LOGICAL_RETIREE_CHANGED")
            removed += f.stat().st_size
            f.unlink()
        dump.with_suffix(".retired.json").write_text(
            json.dumps(
                {
                    "at": datetime.now(UTC).isoformat(),
                    "reason": "THREE_VERIFIED_NEWER_LOCAL_LOGICALS_AND_RESTORED_OFFSITE_BASE",
                }
            )
        )
    return removed


def retire_obsolete_wal():
    """Advance retention only behind a freshly verified, restored offsite base."""
    expected = anchor()
    stamp = next(iter(expected)).split("/")[1]
    proof = RUNTIME / "physical-backups" / stamp
    drill = json.loads((proof / "RESTORE-VERIFIED.json").read_text())
    if datetime.now(UTC).timestamp() - drill["verified_epoch"] > 36 * 3600:
        return {"status": "NEW_BASE_REQUIRED"}
    manifest = json.loads((proof / "backup_manifest").read_text())["WAL-Ranges"][0]
    timeline = manifest["Timeline"]
    newest = wal_segment(manifest["Start-LSN"])
    ranges = []
    for receipt in (RUNTIME / "physical-backups").glob("*/RESTORE-VERIFIED.json"):
        if (receipt.parent / "RETIRED.json").exists():
            continue
        data = json.loads(receipt.read_text())
        m = json.loads((receipt.parent / "backup_manifest").read_text())["WAL-Ranges"][0]
        if data.get("manifest_verified") and data.get("wal_replay_verified"):
            ranges.append(
                (m["Timeline"], wal_segment(m["Start-LSN"]), wal_segment(data["target_lsn"]))
            )
    ledger_path = RUNTIME / "offsite-wal-receipt.json"
    ledger = json.loads(ledger_path.read_text())
    names = [
        k.removeprefix("wal/")
        for k in ledger.get("files", {})
        if k.startswith("wal/") and obsolete_wal(k.removeprefix("wal/"), timeline, newest, ranges)
    ]
    names = names[:1024]
    code = r"""import pathlib,hashlib,json,sys,time,re
root=pathlib.Path('/var/lib/gift-radar-windows-backup').resolve();data=json.load(sys.stdin)
for name,digest in data['anchor'].items():
 p=root/name
 assert p.resolve().is_relative_to(root) and not p.is_symlink()
 with p.open('rb') as f:assert hashlib.file_digest(f,'sha256').hexdigest()==digest
removed=[];size=0
for name in data['wal']:
 assert re.fullmatch(r'[0-9A-F]{24}\.gz',name)
 p=root/'wal'/name
 assert p.resolve().parent==root/'wal' and not p.is_symlink()
 if not p.exists():removed.append(name)
 elif p.stat().st_mtime<time.time()-86400:
  size+=p.stat().st_size;p.unlink();removed.append(name)
print(json.dumps({'removed_names':removed,'removed_bytes':size}))
"""
    result = ssh(code, json.dumps({"anchor": expected, "wal": names}).encode())
    # Keep the active WAL receipt bounded. Obsolete LSNs are skipped by the
    # uploader's base scope; retirement evidence is append-only, never repeatedly
    # serialized into a growing multi-year checkpoint.
    retired = []
    for name in result["removed_names"]:
        key = "wal/" + name
        retired.append({"name": key, **ledger["files"].pop(key), "verified_new_base": stamp})
    if retired:
        with (RUNTIME / "offsite-retired-wal.jsonl").open("a", encoding="utf-8") as audit:
            audit.write(json.dumps({"at": datetime.now(UTC).isoformat(), "files": retired}) + "\n")
            audit.flush()
            os.fsync(audit.fileno())
    ledger["retention_scope"] = {
        "newest_verified_base": stamp,
        "start_segment": newest,
        "timeline": timeline,
        "preserved_tested_ranges": ranges,
    }
    tmp = ledger_path.with_suffix(".partial")
    tmp.write_text(json.dumps(ledger, indent=2))
    tmp.replace(ledger_path)
    # After both archive copies and recovery are verified, obsolete local WAL
    # before that base is not required by either retained recovery contract.
    folder = RUNTIME / "wal-archive"
    local_removed = 0
    for path in sorted(folder.glob("*.gz"))[:20000]:
        if not obsolete_wal(path.name, timeline, newest, ranges) or path.is_symlink():
            continue
        if path.resolve().parent != folder.resolve():
            raise RuntimeError("UNSAFE_WAL_PATH")
        stat = path.stat()
        if stat.st_mtime > datetime.now(UTC).timestamp() - 86400:
            continue
        local_removed += stat.st_size
        path.unlink()
    return {
        "status": "VERIFIED_NEW_BASE_RETENTION",
        "anchor": stamp,
        "remote_removed_bytes": result["removed_bytes"],
        "local_removed_bytes": local_removed,
        "old_tested_points_preserved": len(ranges),
    }


def cleanup_staging():
    """Caller holds PhysicalBackup mutex: discard only stale incomplete tar staging."""
    root = RUNTIME / "physical-backups"
    removed = 0
    allowed = {"base.tar.zst", "pg_wal.tar", "pg_wal.tar.gz", "pg_wal.tar.zst", "backup_manifest"}
    for folder in root.iterdir():
        if not folder.is_dir() or folder.is_symlink() or folder.is_junction():
            continue
        if folder.resolve().parent != root.resolve() or not re.fullmatch(
            r"[0-9]{8}T[0-9]{6}Z", folder.name
        ):
            continue
        if (folder / "COMPLETE.json").exists():
            continue
        items = list(folder.iterdir())
        if not items or any(
            not p.is_file() or p.is_symlink() or p.name not in allowed for p in items
        ):
            continue
        if max(p.stat().st_mtime for p in items) > datetime.now(UTC).timestamp() - 48 * 3600:
            continue
        for p in items:
            removed += p.stat().st_size
            p.unlink()
        folder.rmdir()
    print(json.dumps({"stale_incomplete_staging_removed_bytes": removed}))


def physical_phase():
    folders = sorted((RUNTIME / "physical-backups").glob("*/base.tar.zst"), reverse=True)
    folders = [p.parent for p in folders if not (p.parent / "RETIRED.json").exists()]
    if not folders:
        return "UNKNOWN"
    folder = folders[0]
    if not (folder / "COMPLETE.json").exists():
        return "CREATING"
    proof = folder / "RESTORE-VERIFIED.json"
    if not proof.exists():
        if (folder / "RESTORE-FAILED.json").exists():
            return "RESTORE_FAILED"
        return "VERIFYING"
    if (
        datetime.now(UTC).timestamp() - json.loads(proof.read_text()).get("verified_epoch", 0)
        > 36 * 3600
    ):
        return "STALE_BASE"
    pending = runpy.run_path(str(ROOT / "scripts/offsite-backup.py"))["physical_priority"](RUNTIME)
    return "OFFSITE_PENDING" if pending else "BASE_COPIED"


def health_only():
    target = RUNTIME / "disk-backup-status.json"
    try:
        report = json.loads(target.read_text())
    except (OSError, ValueError):
        report = {"retention_status": "UNKNOWN_NOT_CHECKED", "offsite_status": "UNKNOWN"}
    free = shutil.disk_usage(ROOT).free
    report["physical_phase"] = physical_phase()
    report.update(
        checked_at=datetime.now(UTC).isoformat(),
        free_bytes=free,
        free_bytes_after=free,
        status=disk_status(free),
    )
    temporary = target.with_name(target.name + ".health." + str(os.getpid()) + ".partial")
    temporary.write_text(json.dumps(report, indent=2), encoding="utf-8")
    temporary.replace(target)
    print(
        json.dumps(
            {
                "disk_status": report["status"],
                "free_bytes": free,
                "retention_status": report["retention_status"],
            }
        )
    )


def main(apply=False, max_bytes=4 * GIB, remote_retention=False):
    now = datetime.now(UTC)
    free = shutil.disk_usage(ROOT).free
    report = {
        "checked_at": now.isoformat(),
        "free_bytes": free,
        "status": disk_status(free),
        "local_warning_bytes": 40 * GIB,
        "critical_bytes": 10 * GIB,
        "target_free_bytes": 64 * GIB,
        "physical_phase": physical_phase(),
        "collection_stopped": False,
        "deleted_production_rows": 0,
        "deleted_source_wal": 0,
        "mode": "APPLY" if apply else "DRY_RUN",
        "removed_local_verified_wal_bytes": 0,
    }
    try:
        config = json.loads((RUNTIME / "offsite-config.json").read_text())
        if config != {"host": "VPS1_HOST", "directory": "/var/lib/gift-radar-windows-backup"}:
            raise RuntimeError("DESTINATION_MISMATCH")
        if apply and remote_retention:
            report["removed_stale_transport_bytes"] = cleanup_wal_transport()
            report["removed_obsolete_remote_logical_bytes"] = retire_remote_logicals()
            report["removed_old_physical_remote_bytes"] = retire_old_physical()
            report["removed_old_local_logical_bytes"] = retire_old_local_logicals()
            report["wal_chain_retention"] = retire_obsolete_wal()
        remote_disk = ssh(
            "import shutil,json;print(json.dumps({'free_bytes':"
            "shutil.disk_usage('/var/lib/gift-radar-windows-backup').free}))",
            timeout=30,
        )
        report["offsite_checked_at"] = datetime.now(UTC).isoformat()
        report["offsite_free_bytes"] = remote_disk["free_bytes"]
        report["offsite_status"] = disk_status(remote_disk["free_bytes"])
        ledger = json.loads((RUNTIME / "offsite-wal-receipt.json").read_text()).get("files", {})
        candidates = (
            wal_candidates(
                RUNTIME / "wal-archive", ledger, now, min(max_bytes, max(1, 64 * GIB - free))
            )
            if free < 64 * GIB
            else []
        )
        report["eligible_files"] = len(candidates)
        report["eligible_bytes"] = sum(r["bytes"] for r in candidates)
        if apply and candidates:
            expected = anchor()
            expected.update({"wal/" + r["name"]: r["sha256"] for r in candidates})
            code = """import pathlib,hashlib,json,sys,shutil
root=pathlib.Path('/var/lib/gift-radar-windows-backup').resolve()
results={}
for name,digest in json.load(sys.stdin).items():
 p=root/name
 if not p.is_symlink() and p.resolve().is_relative_to(root) and p.is_file():
  with p.open('rb') as f:actual=hashlib.file_digest(f,'sha256').hexdigest()
  if actual==digest:results[name]=actual
print(json.dumps(results))
"""
            verified = ssh(code, json.dumps(expected).encode())
            anchor_ok = all(
                verified.get(k) == v for k, v in expected.items() if k.startswith("physical/")
            )
            wal_proof = {
                k.removeprefix("wal/"): v for k, v in verified.items() if k.startswith("wal/")
            }
            report["offsite_anchor_verified"] = anchor_ok
            report["remote_verified_wal_files"] = len(wal_proof)
            proofs = RUNTIME / "wal-retention-proofs"
            proofs.mkdir(exist_ok=True)
            proof_path = proofs / (now.strftime("%Y%m%dT%H%M%SZ") + ".json")
            proof_path.write_text(
                json.dumps(
                    {
                        "checked_at": datetime.now(UTC).isoformat(),
                        "anchor": expected,
                        "candidates": candidates,
                        "remote_verified": verified,
                    },
                    indent=2,
                )
            )
            report["wal_proof_file"] = proof_path.name
            report["removed_local_verified_wal_bytes"] = evict_verified(
                RUNTIME / "wal-archive", candidates, wal_proof, anchor_ok
            )
        report["retention_status"] = (
            "NEW_BASE_REQUIRED"
            if report.get("wal_chain_retention", {}).get("status") == "NEW_BASE_REQUIRED"
            else "VERIFIED_NEW_BASE_RETENTION"
            if report.get("wal_chain_retention", {}).get("status") == "VERIFIED_NEW_BASE_RETENTION"
            else "OFFSITE_VERIFIED_CACHE_ONLY"
        )
    except Exception as exc:
        report["retention_status"] = "BLOCKED_NO_DELETION"
        report["error_code"] = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
    report["free_bytes_after"] = shutil.disk_usage(ROOT).free
    report["status"] = disk_status(report["free_bytes_after"])
    report["finished_at"] = datetime.now(UTC).isoformat()
    target = RUNTIME / "disk-backup-status.json"
    temp = target.with_suffix(".partial")
    temp.write_text(json.dumps(report, indent=2), encoding="utf-8")
    temp.replace(target)
    with (RUNTIME / "disk-backup-history.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(report) + "\n")
    print(json.dumps(report))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--max-gib", type=int, default=4)
    parser.add_argument("--remote-retention", action="store_true")
    parser.add_argument("--status-only", action="store_true")
    parser.add_argument("--cleanup-staging", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.max_gib <= 40:
        raise SystemExit("INVALID_BUDGET")
    if args.cleanup_staging:
        cleanup_staging()
    elif args.status_only:
        health_only()
    else:
        main(args.apply, args.max_gib * GIB, args.remote_retention)

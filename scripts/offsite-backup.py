"""Copy completed backup artifacts over pinned SSH; verify remote SHA256, no pruning."""

import hashlib
import json
import re
import shlex
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / ".local-runtime"
sys.path.insert(0, str(ROOT))
from app.backup_safety import obsolete_wal, wal_segment  # noqa: E402


def local_digest(path, known):
    """Reuse a verified digest only for an unchanged completed immutable file."""
    stat = path.stat()
    if (
        known.get("bytes") == stat.st_size
        and known.get("local_mtime_ns") == stat.st_mtime_ns
        and re.fullmatch(r"[0-9a-f]{64}", str(known.get("sha256", "")))
    ):
        return known["sha256"]
    return hashlib.file_digest(path.open("rb"), "sha256").hexdigest()


def upload_chunks(worker, count, progress):
    """At most two in flight: a capacity failure must not queue the whole archive."""
    completed = 0
    with ThreadPoolExecutor(max_workers=2) as pool:
        for begin in range(0, count, 2):
            for _ in pool.map(worker, range(begin, min(begin + 2, count))):
                completed += 1
                if completed % 8 == 0:
                    progress(completed)


def physical_priority(state):
    """A newer base/recovery proof must reach offsite before WAL spends its space."""
    folders = sorted((state / "physical-backups").glob("*/base.tar.zst"), reverse=True)
    folders = [p.parent for p in folders if not (p.parent / "RETIRED.json").exists()]
    if not folders:
        return False
    folder = folders[0]
    if not (folder / "COMPLETE.json").exists() or not (folder / "RESTORE-VERIFIED.json").exists():
        return True
    bulk_path = state / "offsite-receipt.json"
    bulk = json.loads(bulk_path.read_text()).get("files", {}) if bulk_path.exists() else {}
    complete = json.loads((folder / "COMPLETE.json").read_text())
    drill = json.loads((folder / "RESTORE-VERIFIED.json").read_text())
    if not (drill.get("manifest_verified") and drill.get("wal_replay_verified")):
        return True
    for name in [
        "base.tar.zst",
        "pg_wal.tar.gz",
        "backup_manifest",
        "COMPLETE.json",
        "RESTORE-VERIFIED.json",
    ]:
        digest = (
            complete["files"][name]["sha256"]
            if name in complete["files"]
            else hashlib.sha256((folder / name).read_bytes()).hexdigest()
        )
        if bulk.get("physical/" + folder.name + "/" + name, {}).get("sha256") != digest:
            return True
    return False


def wal_scope(state):
    """Upload only the active base chain and preserved older tested points."""
    folders = sorted((state / "physical-backups").glob("*/RESTORE-VERIFIED.json"), reverse=True)
    folders = [p.parent for p in folders if not (p.parent / "RETIRED.json").exists()]
    if not folders:
        return None
    newest = json.loads((folders[0] / "backup_manifest").read_text())["WAL-Ranges"][0]
    ranges = []
    for folder in folders:
        m = json.loads((folder / "backup_manifest").read_text())["WAL-Ranges"][0]
        d = json.loads((folder / "RESTORE-VERIFIED.json").read_text())
        if d.get("manifest_verified") and d.get("wal_replay_verified"):
            ranges.append(
                (m["Timeline"], wal_segment(m["Start-LSN"]), wal_segment(d["target_lsn"]))
            )
    return newest["Timeline"], wal_segment(newest["Start-LSN"]), ranges


def main():
    config = json.loads((STATE / "offsite-config.json").read_text())
    # Deliberately fixed backup-only destination; no remote application operations.
    if config != {"host": "VPS1_HOST", "directory": "/var/lib/gift-radar-windows-backup"}:
        raise ValueError("Unexpected offsite destination")
    host = "root@" + config["host"]
    remote = config["directory"]
    options = [
        "-i",
        str(STATE / "vps-deploy" / "id_ed25519"),
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "ConnectTimeout=15",
        "-o",
        "ServerAliveInterval=15",
        "-o",
        "ServerAliveCountMax=3",
    ]

    def ssh(command, body=None, timeout=120, timeout_code="OFFSITE_SSH_TIMEOUT"):
        try:
            result = subprocess.run(
                ["ssh", *options, host, command],
                input=body,
                stdin=subprocess.DEVNULL if body is None else None,
                capture_output=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            raise RuntimeError(timeout_code) from None
        if result.returncode == 42:
            raise RuntimeError("OFFSITE_DISK_HEADROOM_LOW")
        if result.returncode:
            raise RuntimeError("OFFSITE_SSH_FAILED_" + str(result.returncode))
        return result.stdout.decode().strip()

    def upload(path, destination):
        if path.stat().st_size < 32 * 1024 * 1024:
            batch = 'put "' + path.as_posix() + '" "' + destination + '.partial"\n'
            result = subprocess.run(
                ["sftp", *options, "-b", "-", host],
                input=batch.encode(),
                capture_output=True,
                timeout=7200,
            )
            if result.returncode:
                raise RuntimeError("OFFSITE_UPLOAD_FAILED")
            return
        # Resume verified chunks inside ONE partial file. Separate parts plus an
        # assembled archive required twice the disk and exhausted the backup VPS.
        # Old transport format may leave a second full copy in numbered pieces.
        # These are not backups. The completed immutable local source still exists.
        cleanup_parts = (
            "import pathlib,re\nr=pathlib.Path(" + repr(destination + ".parts") + ")\n"
            "root=pathlib.Path(" + repr(remote) + ").resolve()\n"
            "assert not r.is_symlink() and r.resolve().is_relative_to(root)\n"
            "if r.exists():\n"
            " items=list(r.iterdir())\n"
            " assert all(p.is_file() and not p.is_symlink() and "
            "re.fullmatch(r'p[0-9]{8}\\.part(?:\\.partial)?',p.name) for p in items)\n"
            " for p in items:p.unlink()\n"
            " r.rmdir()\n"
        )
        ssh("python3 -c " + shlex.quote(cleanup_parts))
        temporary = destination + ".partial"
        inspect = (
            "import pathlib,hashlib,json\np=pathlib.Path(" + repr(temporary) + ")\n"
            "result={}\n"
            "if p.exists():\n"
            " with p.open('rb') as f:\n"
            "  i=0\n"
            "  while data:=f.read(16777216):\n"
            "   result[str(i)]=hashlib.sha256(data).hexdigest();i+=1\n"
            "print(json.dumps(result))\n"
        )
        known = json.loads(ssh("python3 -c " + shlex.quote(inspect), timeout=1800))
        chunk_size = 16 * 1024 * 1024
        count = (path.stat().st_size + chunk_size - 1) // chunk_size
        free = int(
            ssh(
                "python3 -c "
                + shlex.quote("import shutil;print(shutil.disk_usage(" + repr(remote) + ").free)")
            )
        )
        existing_bytes = int(
            ssh(
                "python3 -c "
                + shlex.quote(
                    "import pathlib;p=pathlib.Path("
                    + repr(temporary)
                    + ");print(p.stat().st_size if p.exists() else 0)"
                )
            )
        )
        if free < max(0, path.stat().st_size - existing_bytes) + 1024**3:
            raise RuntimeError("OFFSITE_DISK_HEADROOM_LOW")

        def part(index):
            with path.open("rb") as incoming:
                incoming.seek(index * chunk_size)
                data = incoming.read(chunk_size)
            digest = hashlib.sha256(data).hexdigest()
            if known.get(str(index)) == digest:
                return
            write = (
                "import pathlib,sys,hashlib,os,shutil\np=pathlib.Path(" + repr(temporary) + ")\n"
                "data=sys.stdin.buffer.read()\n"
                "assert hashlib.sha256(data).hexdigest()==" + repr(digest) + "\n"
                "assert not p.is_symlink()\n"
                "if shutil.disk_usage(p.parent).free<len(data)+1073741824:sys.exit(42)\n"
                "fd=os.open(p,os.O_WRONLY|os.O_CREAT,0o600)\n"
                "with os.fdopen(fd,'r+b') as f:\n"
                " f.seek("
                + str(index * chunk_size)
                + ");f.write(data);f.flush();os.fsync(f.fileno())\n"
            )
            ssh(
                "python3 -c " + shlex.quote(write),
                data,
                timeout=900,
                timeout_code="OFFSITE_PART_TIMEOUT",
            )

        upload_chunks(
            part,
            count,
            lambda index: print(
                "OFFSITE_CHUNKS " + path.name + " " + str(index) + "/" + str(count), flush=True
            ),
        )

        ssh(
            "python3 -c "
            + shlex.quote(
                "import os\nwith open(" + repr(temporary) + ",'r+b') as f:\n"
                " f.truncate(" + str(path.stat().st_size) + ");f.flush();os.fsync(f.fileno())"
            )
        )

    wal_only = "--wal-only" in sys.argv[1:]
    receipt_path = STATE / ("offsite-wal-receipt.json" if wal_only else "offsite-receipt.json")
    receipt = json.loads(receipt_path.read_text()) if receipt_path.exists() else {"files": {}}
    files = receipt["files"]

    def save_receipt():
        temporary = receipt_path.with_suffix(".partial")
        temporary.write_text(json.dumps(receipt, indent=2))
        temporary.replace(receipt_path)

    ssh("umask 077; mkdir -p " + remote)
    roots = [
        ("physical", STATE / "physical-backups"),
        ("backups", STATE / "backups"),
    ]
    if wal_only:
        if physical_priority(STATE):
            raise RuntimeError("OFFSITE_PHYSICAL_PRIORITY")
        folder = STATE / "wal-archive"
        scope = wal_scope(STATE)
        pending = []
        for path in sorted(folder.glob("*.gz")):
            if (
                not re.fullmatch(
                    r"(?:[0-9A-F]{24}(?:\.[0-9A-F]{8}\.backup)?|[0-9A-F]{8}\.history)\.gz",
                    path.name,
                )
                or path.is_symlink()
            ):
                raise ValueError("Unexpected WAL archive")
            if scope and obsolete_wal(path.name, *scope):
                continue  # New full base already contains this historical data.
            if "wal/" + path.name in receipt.get("retired_files", {}):
                continue
            known = files.get("wal/" + path.name, {})
            digest = local_digest(path, known)
            if known.get("sha256") != digest:
                pending.append((path, digest))
                if len(pending) >= 128:
                    break
            else:
                known["local_mtime_ns"] = path.stat().st_mtime_ns
        pending = pending[:128]
        free = int(
            ssh(
                "python3 -c "
                + shlex.quote("import shutil;print(shutil.disk_usage(" + repr(remote) + ").free)")
            )
        )
        budget = max(0, free - 1024**3)
        allowed = []
        for path, digest in pending:
            if path.stat().st_size > budget:
                break
            budget -= path.stat().st_size
            allowed.append((path, digest))
        if pending and not allowed:
            raise RuntimeError("OFFSITE_DISK_HEADROOM_LOW")
        pending = allowed
        # Persist fingerprints of already verified files before a later network
        # failure; pending uploads still have no successful receipt entries.
        save_receipt()
        ssh("umask 077; mkdir -p " + remote + "/wal")

        def group_upload(group):
            if not group:
                return
            batch = "".join(
                'put "' + path.as_posix() + '" "' + remote + "/wal/" + path.name + '.partial"\n'
                for path, _ in group
            )
            result = subprocess.run(
                ["sftp", *options, "-b", "-", host],
                input=batch.encode(),
                capture_output=True,
                timeout=7200,
            )
            if result.returncode:
                raise RuntimeError("OFFSITE_WAL_BATCH_FAILED")

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(group_upload, [pending[i::4] for i in range(4)]))
        if pending:
            expected = {path.name: digest for path, digest in pending}
            verify = (
                "import pathlib,json,hashlib,sys,os\n"
                "root=pathlib.Path(" + repr(remote + "/wal") + ")\n"
                "for name,digest in json.load(sys.stdin).items():\n"
                " p=root/(name+'.partial');target=root/name\n"
                " assert hashlib.file_digest(p.open('rb'),'sha256').hexdigest()==digest\n"
                " if target.exists():\n"
                "  assert hashlib.file_digest(target.open('rb'),'sha256').hexdigest()==digest\n"
                "  p.unlink()\n"
                " else: os.rename(p,target)\n"
                " fd=os.open(target,os.O_RDONLY);os.fsync(fd);os.close(fd)\n"
                "fd=os.open(root,os.O_RDONLY);os.fsync(fd);os.close(fd)\n"
                "print('VERIFIED')\n"
            )
            if (
                ssh(
                    "python3 -c " + shlex.quote(verify),
                    json.dumps(expected).encode(),
                    timeout=1800,
                    timeout_code="OFFSITE_WAL_HASH_TIMEOUT",
                )
                != "VERIFIED"
            ):
                raise RuntimeError("OFFSITE_WAL_VERIFY_FAILED")
            for path, digest in pending:
                files["wal/" + path.name] = {
                    "sha256": digest,
                    "bytes": path.stat().st_size,
                    "local_mtime_ns": path.stat().st_mtime_ns,
                }
            receipt["last_success_at"] = datetime.now(UTC).isoformat()
        roots = []
    for category, folder in roots:
        if not folder.exists():
            continue
        for path in sorted(folder.rglob("*")):
            if not path.is_file() or path.suffix == ".partial" or path.name.startswith("."):
                continue
            if path.is_symlink() or not re.fullmatch(r"[A-Za-z0-9_.-]+", path.name):
                raise ValueError("Unexpected backup filename")
            if category == "wal" and not re.fullmatch(
                r"(?:[0-9A-F]{24}(?:\.[0-9A-F]{8}\.backup)?|[0-9A-F]{8}\.history)\.gz",
                path.name,
            ):
                continue
            if category == "physical" and path.name not in {
                "base.tar.zst",
                "pg_wal.tar.zst",
                "pg_wal.tar.gz",
                "backup_manifest",
                "COMPLETE.json",
                "RESTORE-VERIFIED.json",
            }:
                continue
            if (
                category == "physical"
                and (path.parent / "pg_wal.tar").exists()
                and not (path.parent / "pg_wal.tar.gz").exists()
            ):
                continue
            if (
                category == "backups"
                and not path.with_name(
                    path.name.split(".")[0].split("-visual")[0] + ".json"
                ).exists()
            ):
                continue  # Only completed full-backup sets.
            if category == "physical" and not (path.parent / "COMPLETE.json").exists():
                continue
            if category == "physical" and not (path.parent / "RESTORE-VERIFIED.json").exists():
                continue  # Do not race a large upload against its recovery drill.
            if category == "physical" and not (path.parent / ".offsite-ready").exists():
                continue
            relative = category + "/" + path.relative_to(folder).as_posix()
            if relative in receipt.get("retired_files", {}):
                continue
            digest = local_digest(path, files.get(relative, {}))
            if files.get(relative, {}).get("sha256") == digest:
                modified = path.stat().st_mtime_ns
                if files[relative].get("local_mtime_ns") != modified:
                    files[relative]["local_mtime_ns"] = modified
                    save_receipt()
                continue
            destination = remote + "/" + relative
            ssh("umask 077; mkdir -p " + destination.rsplit("/", 1)[0])
            # SFTP batch text is data, not shell interpolation. Paths are project-generated.
            upload(path, destination)
            actual = ssh(
                "sha256sum " + destination + ".partial",
                timeout=1800,
                timeout_code="OFFSITE_ARCHIVE_HASH_TIMEOUT",
            ).split()[0]
            if actual != digest:
                raise RuntimeError("OFFSITE_CHECKSUM_MISMATCH")
            # Refuse to replace an immutable remote archive with different content.
            ssh(
                "if test -e "
                + destination
                + '; then test "$(sha256sum '
                + destination
                + " | cut -d ' ' -f 1)\" = "
                + digest
                + " && rm -- "
                + destination
                + ".partial; else mv "
                + destination
                + ".partial "
                + destination
                + "; fi",
                timeout=1800,
                timeout_code="OFFSITE_EXISTING_HASH_TIMEOUT",
            )
            ssh("sync -f " + destination, timeout=300, timeout_code="OFFSITE_SYNC_TIMEOUT")
            files[relative] = {
                "sha256": digest,
                "bytes": path.stat().st_size,
                "local_mtime_ns": path.stat().st_mtime_ns,
            }
            receipt["last_success_at"] = datetime.now(UTC).isoformat()
            temporary = receipt_path.with_suffix(".partial")
            temporary.write_text(json.dumps(receipt, indent=2))
            temporary.replace(receipt_path)
            print("OFFSITE_VERIFIED " + relative, flush=True)
            if path.stat().st_size >= 32 * 1024 * 1024:
                count = (path.stat().st_size + 16 * 1024 * 1024 - 1) // (16 * 1024 * 1024)
                cleanup = (
                    "import pathlib\nroot=pathlib.Path(" + repr(destination + ".parts") + ")\n"
                    "for i in range(" + str(count) + "):\n"
                    " p=root/('p'+str(i).zfill(8)+'.part')\n"
                    " if p.exists(): p.unlink()\n"
                    "try: root.rmdir()\nexcept OSError: pass\n"
                )
                # Only numbered transport pieces of an already checksum-verified,
                # durable full archive are removed. Backups/WAL are never pruned.
                ssh("python3 -c " + shlex.quote(cleanup))
    receipt["last_checked_at"] = datetime.now(UTC).isoformat()
    temporary = receipt_path.with_suffix(".partial")
    temporary.write_text(json.dumps(receipt, indent=2))
    temporary.replace(receipt_path)
    print("OFFSITE_OK", flush=True)


if __name__ == "__main__":
    try:
        print(
            "OFFSITE_WAL_STARTED" if "--wal-only" in sys.argv else "OFFSITE_BULK_STARTED",
            flush=True,
        )
        main()
    except Exception as error:
        code = str(error)
        if not isinstance(error, RuntimeError) or not re.fullmatch(r"[A-Z_0-9]+", code):
            code = type(error).__name__
        print("OFFSITE_FAILED " + code, file=sys.stderr)
        sys.exit(1)

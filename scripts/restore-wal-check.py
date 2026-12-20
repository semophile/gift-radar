"""restore_command for an isolated recovery drill, never the production directory."""

import gzip
import hashlib
import io
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def remote_archive(name):
    """Read only from the pinned existing backup host, verified by its receipt."""
    if not re.fullmatch(r"[0-9A-F]{24}|[0-9A-F]{8}\.history", name):
        raise ValueError("UNSAFE_WAL_NAME")
    runtime = ROOT / ".local-runtime"
    ledger = json.loads((runtime / "offsite-wal-receipt.json").read_text()).get("files", {})
    expected = ledger.get("wal/" + name + ".gz", {})
    if not expected.get("sha256") or not 0 < expected.get("bytes", 0) <= 64 * 1024**2:
        raise ValueError("WAL_OFFSITE_PROOF_MISSING")
    result = subprocess.run(
        [
            "ssh",
            "-i",
            str(runtime / "vps-deploy/id_ed25519"),
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            "ConnectTimeout=10",
            "root@VPS1_HOST",
            "cat /var/lib/gift-radar-windows-backup/wal/" + name + ".gz",
        ],
        capture_output=True,
        timeout=45,
    )
    if (
        result.returncode
        or len(result.stdout) != expected["bytes"]
        or hashlib.sha256(result.stdout).hexdigest() != expected["sha256"]
    ):
        raise ValueError("WAL_OFFSITE_HASH_MISMATCH")
    return result.stdout


def main():
    name, destination = sys.argv[1:]
    if not re.fullmatch(r"[0-9A-F]{24}|[0-9A-F]{8}\.history", name):
        return 1
    target = Path(destination).resolve()
    if not target.is_relative_to(ROOT / ".local-runtime" / "recovery-check"):
        return 1
    source = ROOT / ".local-runtime" / "wal-archive" / (name + ".gz")
    if source.exists():
        # The streamed backup can end in a valid but only partially filled
        # segment. A completed archive must take precedence for later PITR.
        incoming = gzip.open(source, "rb")
    elif (target.parent / name).is_file():
        # No completed local segment: let PostgreSQL try the streamed copy.
        return 1
    else:
        incoming = gzip.GzipFile(fileobj=io.BytesIO(remote_archive(name)), mode="rb")
    staging = target.with_name(target.name + ".restore-partial")
    try:
        with incoming, staging.open("wb") as output:
            shutil.copyfileobj(incoming, output)
        staging.replace(target)
    finally:
        staging.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(1)

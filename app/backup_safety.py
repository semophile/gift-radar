"""Disk protection: only offsite-verified immutable WAL may leave the local cache."""

import hashlib
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

GIB = 1024**3
WAL = re.compile(r"[0-9A-F]{24}\.gz")


def disk_status(free: int) -> str:
    return "CRITICAL" if free < 10 * GIB else "WARNING" if free < 40 * GIB else "OK"


def wal_candidates(folder: Path, ledger: dict, now: datetime, budget: int) -> list[dict]:
    if not 0 < budget <= 40 * GIB:
        raise ValueError("INVALID_RETENTION_BUDGET")
    root = folder.resolve()
    result = []
    size = 0
    for path in sorted(folder.glob("*.gz")):
        if not WAL.fullmatch(path.name) or path.is_symlink() or not path.is_file():
            continue
        stat = path.stat()
        known = ledger.get("wal/" + path.name, {})
        if datetime.fromtimestamp(stat.st_mtime, UTC) > now - timedelta(hours=24):
            continue
        if stat.st_size != known.get("bytes") or stat.st_mtime_ns != known.get("local_mtime_ns"):
            continue
        if not re.fullmatch(r"[0-9a-f]{64}", str(known.get("sha256", ""))):
            continue
        if not path.resolve().is_relative_to(root):
            raise ValueError("UNSAFE_WAL_PATH")
        if size + stat.st_size > budget:
            break
        result.append(
            {
                "name": path.name,
                "bytes": stat.st_size,
                "sha256": known["sha256"],
                "mtime_ns": stat.st_mtime_ns,
            }
        )
        size += stat.st_size
    return result


def evict_verified(
    folder: Path, candidates: list[dict], remote_proof: dict, anchor_verified: bool
) -> int:
    """Fail closed. Source WAL and local backups are never eligible paths."""
    if not anchor_verified:
        raise ValueError("OFFSITE_RECOVERY_ANCHOR_UNVERIFIED")
    root = folder.resolve()
    if folder.is_symlink() or folder.is_junction():
        raise ValueError("UNSAFE_ARCHIVE_ROOT")
    if root.name != "wal-archive" or root.parent.name != ".local-runtime":
        raise ValueError("UNSAFE_ARCHIVE_ROOT")
    removed = 0
    for row in candidates:
        if not WAL.fullmatch(row["name"]):
            raise ValueError("UNSAFE_WAL_NAME")
        path = root / row["name"]
        if path.is_symlink() or path.resolve().parent != root:
            raise ValueError("UNSAFE_WAL_PATH")
        if remote_proof.get(row["name"]) != row["sha256"]:
            continue
        stat = path.stat()
        if (stat.st_size, stat.st_mtime_ns) != (row["bytes"], row["mtime_ns"]):
            continue
        with path.open("rb") as incoming:
            digest = hashlib.file_digest(incoming, "sha256").hexdigest()
        if digest != row["sha256"]:
            continue
        path.unlink()
        removed += stat.st_size
    return removed


def wal_segment(lsn: str) -> int:
    a, b = lsn.split("/")
    return ((int(a, 16) << 32) + int(b, 16)) // 16777216


def obsolete_wal(
    name: str, timeline: int, newest_start: int, retained_ranges: list[tuple[int, int, int]]
) -> bool:
    """Keep continuous WAL from newest verified base and each older tested point."""
    if not WAL.fullmatch(name):
        return False
    token = name[:-3]
    line = int(token[:8], 16)
    segment = int(token[8:16], 16) * 256 + int(token[16:24], 16)
    if line != timeline or segment >= newest_start:
        return False
    return not any(line == t and first <= segment <= last for t, first, last in retained_ranges)

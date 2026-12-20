"""PostgreSQL archive_command: immutable, compressed local WAL, no credentials."""

import gzip
import hashlib
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def archive(source: Path, name: str, folder: Path) -> None:
    if not re.fullmatch(r"[0-9A-F]{24}(?:\.[0-9A-F]{8}\.backup)?|[0-9A-F]{8}\.history", name):
        raise ValueError("Unexpected WAL filename")
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / (name + ".gz")
    digest = hashlib.file_digest(source.open("rb"), "sha256").digest()
    if target.exists():
        with gzip.open(target, "rb") as existing:
            if hashlib.file_digest(existing, "sha256").digest() != digest:
                raise ValueError("Immutable WAL collision")
        return
    temporary = folder / (name + ".partial")
    with source.open("rb") as incoming, temporary.open("wb") as raw:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as output:
            while chunk := incoming.read(1024 * 1024):
                output.write(chunk)
        raw.flush()
        os.fsync(raw.fileno())
    # Link fails if an existing archive appeared; never overwrite archived WAL.
    os.link(temporary, target)
    temporary.unlink()


if __name__ == "__main__":
    try:
        archive(Path(sys.argv[1]), sys.argv[2], ROOT / ".local-runtime" / "wal-archive")
    except Exception:
        print("WAL_ARCHIVE_FAILED", file=sys.stderr)
        sys.exit(1)

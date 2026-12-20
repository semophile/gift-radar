"""Online physical base backup for WAL recovery; separate from logical dumps."""

import gzip
import hashlib
import json
import os
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sqlalchemy.engine import make_url  # noqa: E402

from app.config import Settings  # noqa: E402


def main():
    url = make_url(Settings().database_url.get_secret_value())
    if url.host != "127.0.0.1" or url.port != 54339:
        raise ValueError("Unexpected cluster")
    if shutil.disk_usage(ROOT).free < 40 * 1024**3:
        raise RuntimeError("LOCAL_BACKUP_HEADROOM_LOW")
    target = (
        ROOT / ".local-runtime" / "physical-backups" / datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    )
    target.mkdir(parents=True, exist_ok=False)
    env = os.environ.copy()
    env.update(
        PGHOST=url.host, PGPORT=str(url.port), PGUSER=url.username, PGPASSWORD=url.password or ""
    )
    result = subprocess.run(
        [
            "C:/Program Files/PostgreSQL/17/bin/pg_basebackup.exe",
            "--format=tar",
            "--compress=client-zstd:3",
            "--wal-method=stream",
            "--checkpoint=fast",
            "--max-rate=50M",
            "--pgdata=" + str(target),
            "--manifest-checksums=SHA256",
            "--no-password",
        ],
        env=env,
        capture_output=True,
    )
    if result.returncode:
        raise RuntimeError("PHYSICAL_BACKUP_FAILED")
    wal = target / "pg_wal.tar"
    if wal.exists():
        compressed = target / "pg_wal.tar.gz.partial"
        with wal.open("rb") as incoming, gzip.open(compressed, "wb", compresslevel=3) as output:
            shutil.copyfileobj(incoming, output)
        compressed.rename(target / "pg_wal.tar.gz")
    files = {
        p.name: {
            "bytes": p.stat().st_size,
            "sha256": hashlib.file_digest(p.open("rb"), "sha256").hexdigest(),
        }
        for p in target.iterdir()
        if p.is_file()
    }
    (target / "COMPLETE.json").write_text(
        json.dumps(
            {
                "completed_at": datetime.now(UTC).isoformat(),
                "files": files,
                "restore_tested": False,
                "cluster_wide": True,
            },
            indent=2,
        )
    )
    (target / ".offsite-ready").touch()
    print("PHYSICAL_BACKUP_COMPLETE " + target.name)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print("PHYSICAL_BACKUP_FAILED " + type(error).__name__, file=sys.stderr)
        sys.exit(1)

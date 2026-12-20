"""Full native PostgreSQL backup. No retention deletion and no secret output."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from sqlalchemy.engine import make_url  # noqa: E402

from app.config import Settings  # noqa: E402


def main():
    url = make_url(Settings().database_url.get_secret_value())
    if url.host != "127.0.0.1" or url.database != "gift_radar_windows_20261016":
        raise ValueError("Refuse unexpected production database")
    if shutil.disk_usage(ROOT).free < 20 * 1024**3:
        raise RuntimeError("LOCAL_BACKUP_HEADROOM_LOW")
    folder = ROOT / ".local-runtime" / "backups"
    folder.mkdir(exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    target = folder / (stamp + ".dump")
    temporary = target.with_suffix(".partial")
    env = os.environ.copy()
    env.update(
        PGHOST=url.host, PGPORT=str(url.port), PGUSER=url.username, PGPASSWORD=url.password or ""
    )
    binaries = Path("C:/Program Files/PostgreSQL/17/bin")
    for tool, args in [
        ("pg_dump", ["-Fc", "-Z", "zstd:3", "-f", str(temporary), url.database]),
        ("pg_restore", ["--list", str(temporary)]),
    ]:
        result = subprocess.run(
            [str(binaries / (tool + ".exe")), *args], env=env, capture_output=True
        )
        if result.returncode:
            raise RuntimeError("Backup tool failed: " + tool)
    temporary.rename(target)
    cache = ROOT / ".local-runtime" / "visual-assets"
    assets = folder / (stamp + "-visual.tar.gz")
    hashes = {}
    with tarfile.open(assets, "w:gz") as archive:
        for path in sorted(cache.glob("*.image")):
            digest = hashlib.file_digest(path.open("rb"), "sha256").hexdigest()
            if digest != path.stem:
                raise ValueError("Visual cache hash mismatch")
            hashes[path.name] = digest
            archive.add(path, arcname="visual-assets/" + path.name, recursive=False)
    receipt = {
        "at": stamp,
        "database": url.database,
        "archive_readable": True,
        "sha256": hashlib.file_digest(target.open("rb"), "sha256").hexdigest(),
        "bytes": target.stat().st_size,
        "visual_hashes": hashes,
        "visual_archive_sha256": hashlib.file_digest(assets.open("rb"), "sha256").hexdigest(),
        "restore_tested": False,
        "retention_deletion": False,
    }
    (folder / (stamp + ".json")).write_text(json.dumps(receipt, indent=2))
    print(json.dumps({k: v for k, v in receipt.items() if k != "visual_hashes"}))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print("SAFE_BACKUP_FAILED: " + type(error).__name__)
        raise SystemExit(1) from None

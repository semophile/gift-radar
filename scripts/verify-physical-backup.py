"""Recover a physical backup into a fresh isolated cluster; never overwrite production."""

import asyncio
import hashlib
import json
import re
import subprocess
import sys
import time
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import Settings  # noqa: E402
from app.db import database  # noqa: E402

BIN = Path("C:/Program Files/PostgreSQL/17/bin")


def cleanup_failed_drill(stamp):
    """Discard only a stopped derived clone; keep source archives and error logs."""
    import shutil

    if not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z", stamp):
        raise ValueError("Unexpected backup identifier")
    source = ROOT / ".local-runtime" / "physical-backups" / stamp
    target = ROOT / ".local-runtime" / "recovery-check" / stamp
    if not (source / "COMPLETE.json").is_file():
        return
    if target.exists():
        if (
            target.resolve().parent != (ROOT / ".local-runtime" / "recovery-check").resolve()
            or target.is_symlink()
            or target.is_junction()
            or (target / "postmaster.pid").exists()
            or any(p.is_symlink() or p.is_junction() for p in target.rglob("*"))
        ):
            raise RuntimeError("FAILED_CLONE_CLEANUP_REFUSED")
        shutil.rmtree(target)
    (source / "RESTORE-FAILED.json").write_text(
        json.dumps(
            {
                "status": "RESTORE_FAILED",
                "failed_epoch": time.time(),
                "temporary_clone_removed": not target.exists(),
                "automatic_retry": False,
            }
        )
    )


def command(args, log, timeout=3600):
    with log.open("ab") as output:
        result = subprocess.run(args, stdout=output, stderr=output, timeout=timeout)
    if result.returncode:
        raise RuntimeError("RECOVERY_TOOL_FAILED")


async def wait_for_sql(clone, max_wait_seconds=1800):
    deadline = time.monotonic() + max_wait_seconds
    while True:
        try:
            async with clone.connect() as ready:
                await ready.execute(text("SELECT 1"))
            return
        except Exception as error:
            if getattr(error, "sqlstate", None) != "57P03" or time.monotonic() >= deadline:
                raise
            await asyncio.sleep(5)


async def recover(stamp, verified_staging=False, resume=False, cleanup=False):
    import shutil

    recovered_successfully = False
    if not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z", stamp):
        raise ValueError("Unexpected backup identifier")
    source = ROOT / ".local-runtime" / "physical-backups" / stamp
    if not (source / "COMPLETE.json").exists():
        raise ValueError("Incomplete backup")
    target = ROOT / ".local-runtime" / "recovery-check" / stamp
    log = target.parent / (stamp + ".log")
    server_log = target.parent / (stamp + "-postgres.log")
    plan_path = target.parent / (stamp + "-plan.json")
    if resume:
        if (target / "postmaster.pid").exists() or not (target / "recovery.signal").exists():
            raise ValueError("Not a stopped interrupted recovery")
        plan = json.loads(plan_path.read_text())
        if (
            plan["backup"] != stamp
            or "backup successfully verified" not in log.read_text(errors="replace")
            or (target / "backup_manifest").read_bytes()
            != (source / "backup_manifest").read_bytes()
        ):
            raise ValueError("Recovery plan mismatch")
    elif verified_staging:
        # Explicit continuation only before the clone has ever been started.
        # The original successful verifier output is retained, never fabricated.
        if (
            not target.is_dir()
            or (target / "postmaster.pid").exists()
            or "backup successfully verified" not in log.read_text(errors="replace")
        ):
            raise ValueError("No verified unused staging directory")
        manifest = json.loads((source / "backup_manifest").read_text())
        control = next(x for x in manifest["Files"] if x["Path"] == "global/pg_control")
        if (
            control["Checksum-Algorithm"] != "SHA256"
            or hashlib.sha256((target / "global/pg_control").read_bytes()).hexdigest()
            != control["Checksum"].lower()
        ):
            raise ValueError("Staging control file changed; fresh recovery required")
    else:
        manifest = json.loads((source / "backup_manifest").read_text())
        wal_bytes = (
            json.loads((source / "COMPLETE.json").read_text())["files"]
            .get("pg_wal.tar", {})
            .get("bytes", 0)
        )
        required = sum(row.get("Size", 0) for row in manifest["Files"]) + wal_bytes + 12 * 1024**3
        if shutil.disk_usage(ROOT).free < required:
            raise RuntimeError("RESTORE_DRILL_HEADROOM_LOW")
        target.mkdir(parents=True, exist_ok=False)
        # Official pg_basebackup tar files from this cluster, not user-supplied tar.
        command(["tar.exe", "-xf", str(source / "base.tar.zst"), "-C", str(target)], log)
        wal = source / "pg_wal.tar"
        if not wal.exists():
            wal = source / "pg_wal.tar.gz"
        (target / "pg_wal").mkdir(exist_ok=True)
        command(["tar.exe", "-xf", str(wal), "-C", str(target / "pg_wal")], log)
        import shutil

        shutil.copy2(source / "backup_manifest", target / "backup_manifest")
        command([str(BIN / "pg_verifybackup.exe"), str(target)], log)
    cfg = Settings()
    if not resume:
        engine, sessions = database(cfg)
        try:
            async with sessions() as session:
                baseline = await session.scalar(text("SELECT count(*) FROM listing_snapshots"))
            async with engine.connect() as connection:
                connection = await connection.execution_options(isolation_level="AUTOCOMMIT")
                lsn = await connection.scalar(text("SELECT pg_current_wal_lsn()::text"))
                target_wal = await connection.scalar(
                    text("SELECT pg_walfile_name(CAST(CAST(:lsn AS text) AS pg_lsn))"), {"lsn": lsn}
                )
                await connection.execute(text("SELECT pg_switch_wal()"))
                # Archive switch completion is checked by the recovery itself; a
                # missing required WAL must fail the drill, never be waved through.
        finally:
            await engine.dispose()
    if resume:
        baseline, lsn, target_wal = (
            plan["baseline_snapshots"],
            plan["target_lsn"],
            plan["target_wal_file"],
        )
    else:
        plan_path.write_text(
            json.dumps(
                {
                    "backup": stamp,
                    "baseline_snapshots": baseline,
                    "target_lsn": lsn,
                    "target_wal_file": target_wal,
                }
            )
        )
    restore = (
        "C:/Users/nozi/AppData/Local/Programs/Python/Python313/python.exe "
        '"' + (ROOT / "scripts" / "restore-wal-check.py").as_posix() + '" %f "%p"'
    )
    with (target / "postgresql.auto.conf").open("a") as config:
        config.write("\nrestore_command = '" + restore.replace("'", "''") + "'\n")
        config.write("recovery_target_lsn = '" + lsn + "'\n")
        config.write("recovery_target_action = 'promote'\n")
    (target / "recovery.signal").touch()
    options = (
        "-p 54349 -h 127.0.0.1 -c archive_mode=off -c shared_buffers=128MB "
        "-c max_connections=10 -c autovacuum=off -c hot_standby=off -c data_directory="
        + target.as_posix()
    )
    started = False
    try:
        # Start can wait for archive replay; tools/logs never contain credentials.
        command(
            [
                str(BIN / "pg_ctl.exe"),
                "-D",
                str(target),
                "-l",
                str(server_log),
                "-o",
                options,
                "-w",
                "-t",
                "1800",
                "start",
            ],
            log,
            timeout=1830,
        )
        started = True
        url = make_url(cfg.database_url.get_secret_value()).set(port=54349)
        clone = create_async_engine(url.render_as_string(hide_password=False))
        try:
            await wait_for_sql(clone)
            async with clone.connect() as c:
                rows = await c.scalar(text("SELECT count(*) FROM listing_snapshots"))
                in_recovery = await c.scalar(text("SELECT pg_is_in_recovery()"))
                archive_mode = await c.scalar(text("SHOW archive_mode"))
                version = await c.scalar(text("SELECT version_num FROM alembic_version"))
            if (
                in_recovery
                or archive_mode != "off"
                or not rows
                or (baseline is not None and rows < baseline)
            ):
                raise RuntimeError("RECOVERY_INVARIANT_FAILED")
        finally:
            await clone.dispose()
        receipt = {
            "backup": stamp,
            "manifest_verified": True,
            "wal_replay_verified": True,
            "target_lsn": lsn,
            "target_wal_file": target_wal,
            "baseline_snapshots": baseline,
            "restored_snapshots": rows,
            "head": version,
            "isolated_port": 54349,
            "archive_mode": archive_mode,
            "production_overwritten": False,
            "verified_epoch": time.time(),
        }
        (source / "RESTORE-VERIFIED.json").write_text(json.dumps(receipt, indent=2))
        recovered_successfully = True
        print(json.dumps(receipt))
    finally:
        # A timed-out start can leave a recovering postmaster, so also inspect
        # this dedicated directory. Never stop the production data directory.
        if started or (target / "postmaster.pid").exists():
            command(
                [str(BIN / "pg_ctl.exe"), "-D", str(target), "-m", "fast", "-w", "stop"],
                log,
                timeout=120,
            )

        if recovered_successfully and cleanup:
            expected = (ROOT / ".local-runtime" / "recovery-check" / stamp).resolve()
            if (
                target.resolve() != expected
                or target.is_symlink()
                or (target / "postmaster.pid").exists()
            ):
                raise RuntimeError("CLONE_CLEANUP_UNSAFE")
            if any(p.is_symlink() or p.is_junction() for p in target.rglob("*")):
                raise RuntimeError("CLONE_LINKS_REFUSED")
            shutil.rmtree(target)
            print("VERIFIED_TEMP_CLONE_REMOVED")


if __name__ == "__main__":
    try:
        asyncio.run(
            recover(
                sys.argv[1],
                verified_staging="--verified-staging" in sys.argv[2:],
                resume="--resume-interrupted" in sys.argv[2:],
                cleanup="--cleanup" in sys.argv[2:],
            )
        )
    except Exception as error:
        if "--cleanup" in sys.argv[2:]:
            try:
                cleanup_failed_drill(sys.argv[1])
            except Exception:
                print("FAILED_CLONE_CLEANUP_REFUSED")
        print("RECOVERY_CHECK_FAILED " + type(error).__name__)
        sys.exit(1)

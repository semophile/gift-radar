"""A started recovering postmaster is not yet a usable recovery result."""

import runpy
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

wait_for_sql = runpy.run_path(str(Path("scripts/verify-physical-backup.py")))["wait_for_sql"]


class Recovering(Exception):
    sqlstate = "57P03"


class Connection:
    async def execute(self, statement):
        return None


class Clone:
    def __init__(self, errors):
        self.errors = list(errors)
        self.attempts = 0

    @asynccontextmanager
    async def connect(self):
        self.attempts += 1
        if self.errors:
            raise self.errors.pop(0)
        yield Connection()


@pytest.mark.asyncio
async def test_waits_for_recovery_before_accepting_sql(monkeypatch):
    async def no_sleep(seconds):
        return None

    monkeypatch.setattr("asyncio.sleep", no_sleep)
    clone = Clone([Recovering(), Recovering()])
    await wait_for_sql(clone)
    assert clone.attempts == 3


@pytest.mark.asyncio
async def test_does_not_hide_other_connection_errors():
    clone = Clone([PermissionError("synthetic")])
    with pytest.raises(PermissionError):
        await wait_for_sql(clone)
    assert clone.attempts == 1


@pytest.mark.asyncio
async def test_recovery_wait_has_a_deadline():
    clone = Clone([Recovering()])
    with pytest.raises(Recovering):
        await wait_for_sql(clone, max_wait_seconds=0)
    assert clone.attempts == 1

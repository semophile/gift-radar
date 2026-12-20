"""The archive command must never acknowledge corruption or overwrite WAL."""

import gzip
import runpy
from pathlib import Path

import pytest

archive = runpy.run_path(str(Path("scripts/archive-wal.py")))["archive"]


def test_archive_is_immutable_and_idempotent(tmp_path):
    source = tmp_path / "source"
    source.write_bytes(b"synthetic WAL" * 100)
    folder = tmp_path / "archive"
    name = "000000010000000000000001"
    archive(source, name, folder)
    stored = folder / (name + ".gz")
    original = stored.read_bytes()
    archive(source, name, folder)
    assert stored.read_bytes() == original
    assert gzip.decompress(original) == source.read_bytes()
    source.write_bytes(b"different WAL")
    with pytest.raises(ValueError, match="collision"):
        archive(source, name, folder)
    assert stored.read_bytes() == original


def test_archive_rejects_unsafe_names(tmp_path):
    with pytest.raises(ValueError):
        archive(tmp_path / "missing", "../escape", tmp_path / "archive")

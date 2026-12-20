"""Execute the real generated remote chunk program only against synthetic temp files."""

import ast
import hashlib
import io
import runpy
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


def program(path, data, index):
    tree = ast.parse(Path("scripts/offsite-backup.py").read_text())
    assignment = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "write" for t in node.targets)
    )
    return eval(
        compile(ast.Expression(assignment.value), "chunk-test", "eval"),
        {
            "temporary": str(path),
            "digest": hashlib.sha256(data).hexdigest(),
            "index": index,
            "chunk_size": 5,
        },
    )


def test_disjoint_resumable_chunks_preserve_existing_bytes(tmp_path, monkeypatch):
    path = tmp_path / "probe.partial"
    monkeypatch.setattr(shutil, "disk_usage", lambda p: SimpleNamespace(free=10**12))
    for index, data in [(0, b"hello"), (1, b"world")]:
        monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(data)))
        exec(program(path, data, index), {})
    assert path.read_bytes() == b"helloworld"


def test_low_disk_stops_before_partial_write(tmp_path, monkeypatch):
    path = tmp_path / "probe.partial"
    data = b"hello"
    monkeypatch.setattr(shutil, "disk_usage", lambda p: SimpleNamespace(free=100))
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(data)))
    with pytest.raises(SystemExit) as caught:
        exec(program(path, data, 0), {})
    assert caught.value.code == 42
    assert not path.exists()


def test_failed_chunk_does_not_queue_hundreds_of_extra_transfers():
    helper = runpy.run_path("scripts/offsite-backup.py")["upload_chunks"]
    called = []

    def fail(index):
        called.append(index)
        if index == 0:
            raise RuntimeError("DISK_LOW")

    with pytest.raises(RuntimeError, match="DISK_LOW"):
        helper(fail, 1000, lambda n: None)
    assert set(called) <= {0, 1}


def test_bounded_chunks_cover_archive_once():
    helper = runpy.run_path("scripts/offsite-backup.py")["upload_chunks"]
    called = []
    progress = []
    helper(lambda i: called.append(i), 17, progress.append)
    assert sorted(called) == list(range(17))
    assert progress == [8, 16]

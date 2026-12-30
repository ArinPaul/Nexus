import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import grpc
import pytest

from nexus import api_pb2 as pb
from nexus.server import Coordinator, Shard


def backup(shard, destination):
    # Exclusive creation protects any existing backup from replacement.
    with Path(destination).open("xb"):
        pass
    with shard.lock, closing(sqlite3.connect(destination)) as copy:
        shard.db.backup(copy)
        if copy.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise RuntimeError("Backup integrity check failed")


def inspect(path):
    with closing(Shard(path, "corpus.txt")) as shard:
        index = shard.index
        return len(index.length), len(index.postings.get("car", {})), index.total


def test_backup_and_restart(tmp_path):
    folder = tmp_path
    live = folder / "live.db"
    snapshot = folder / "snapshot.db"
    with closing(Shard(live, "corpus.txt")) as shard:

        def write(i):
            shard.Put(pb.Document(id=str(i), text=f"car road item{i}"), None)

        with ThreadPoolExecutor(max_workers=4) as workers:
            list(workers.map(write, range(40)))
        backup(shard, snapshot)
        shard.Put(pb.Document(id="0", text="python compiler"), None)
    assert inspect(snapshot) == (40, 40, 120)
    assert inspect(live) == (40, 39, 119)


def test_backup_refuses_overwrite(tmp_path):
    existing = tmp_path / "snapshot.db"
    existing.write_bytes(b"keep")
    with (
        closing(Shard(":memory:", "corpus.txt")) as shard,
        pytest.raises(FileExistsError),
    ):
        backup(shard, existing)
    assert existing.read_bytes() == b"keep"


def test_storage_failure_leaves_index_intact():
    def abort(code, detail):
        assert code == grpc.StatusCode.INTERNAL
        raise RuntimeError(detail)

    with closing(Shard(":memory:", "corpus.txt")) as shard:
        shard.Put(pb.Document(id="1", text="car"), None)
        shard.db.execute("PRAGMA query_only=ON")
        with pytest.raises(RuntimeError, match="storage failure"):
            shard.Put(pb.Document(id="1", text="road"), SimpleNamespace(abort=abort))
        assert shard.index.trie.suggest("c", 1) == ["car"]
        assert "road" not in shard.index.postings


def test_search_retries_when_epoch_changes():
    with closing(Coordinator([])) as coordinator:
        calls = []

        def invoke(ctx, method, request, end):
            calls.append(method)
            if len(calls) == 1:
                coordinator.epoch += 1
            if method == "Describe":
                return [pb.Stats(count=1, tokens=1)]
            return [pb.Results()]

        coordinator.call = invoke
        coordinator.Find(pb.Query(text="car", k=1), None)
        assert calls == ["Describe", "Describe", "Rank"]

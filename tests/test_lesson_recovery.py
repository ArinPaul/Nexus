from contextlib import closing
from types import SimpleNamespace

import grpc
import pytest

from nexus import api_pb2 as pb
from nexus.lesson_recovery import backup, run
from nexus.server import Coordinator, Shard


def test_backup_and_restart(tmp_path):
    assert run(tmp_path) == ((40, 40, 120), (40, 39, 119))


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

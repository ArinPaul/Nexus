import json
from contextlib import closing
from types import SimpleNamespace

import pytest

from nexus import api_pb2 as pb
from nexus.lesson_cluster import demo
from nexus.managed import Managed, topology
from nexus.replica import Replica


def abort(code, detail):
    raise ValueError(code.name)


def test_failover_migration_restart(tmp_path):
    assert set(demo(tmp_path)) == set(map(str, range(40)))


def test_replica_fencing_and_replay(tmp_path):
    context = SimpleNamespace(abort=abort, invocation_metadata=list)
    batch = pb.Batch(stream="blue", position=1, docs=[pb.Document(id="a", text="car")])
    path = tmp_path / "replica.db"
    with closing(Replica(path, "corpus.txt")) as service:
        assert service.Apply(batch, context).position == 1
        with pytest.raises(ValueError, match="ABORTED"):
            service.Apply(pb.Batch(stream="blue", previous=2, position=3), context)
        with pytest.raises(ValueError, match="PERMISSION_DENIED"):
            service.Put(batch.docs[0], context)
    with closing(Replica(path, "corpus.txt")) as service:
        assert service.Apply(batch, context).position == 1
        assert service.index.total == 1
        with pytest.raises(ValueError, match="FAILED_PRECONDITION"):
            service.Apply(pb.Batch(stream="red"), context)
        with pytest.raises(ValueError, match="UNAVAILABLE"):
            service.Describe(pb.Query(text="car"), context)


def test_duplicate_replica_address(tmp_path):
    config = tmp_path / "layout"
    config.write_text(
        json.dumps({"generation": "a", "groups": {"s": ["localhost:1", "localhost:1"]}})
    )
    with pytest.raises(ValueError, match="duplicate"):
        topology(config)


def test_journal_has_single_writer(tmp_path):
    path = tmp_path / "journal"
    cfg = tmp_path / "config"
    cfg.write_text(
        json.dumps({"generation": "x", "groups": {"a": ["127.0.0.1:1", "127.0.0.1:2"]}})
    )
    with closing(Managed(path, cfg)), pytest.raises(BlockingIOError):
        Managed(path, cfg)


def test_snapshot_cold_recovery(tmp_path):
    import sqlite3

    from nexus.server import Shard
    from nexus.snapshot import snapshot

    db = tmp_path / "journal.db"
    config = tmp_path / "layout.json"
    config.write_text(
        json.dumps({"generation": "a", "groups": {"x": ["127.0.0.1:1", "127.0.0.1:2"]}})
    )
    path = tmp_path / "copy.db"
    with closing(Managed(db, config)) as hub:
        with hub.db:
            hub.db.execute("INSERT INTO events(id,body) VALUES ('a','car')")
        assert snapshot(db, path) == 1
        with pytest.raises(FileExistsError):
            snapshot(db, path)
    with closing(sqlite3.connect(path)) as restored:
        assert restored.execute("SELECT id,body FROM events").fetchall() == [
            ("a", "car")
        ]
    replica = tmp_path / "r.db"
    Replica(replica, "corpus.txt").close()
    with pytest.raises(ValueError, match="replica"):
        Shard(replica, "corpus.txt")

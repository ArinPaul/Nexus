import json
import time
from contextlib import ExitStack, closing
from types import SimpleNamespace

import grpc
import pytest

from nexus import api_pb2 as pb
from nexus import api_pb2_grpc as rpc
from nexus.managed import Managed, members, topology
from nexus.replica import Replica
from nexus.server import serve


def abort(code, detail):
    raise ValueError(code.name)


def wait(hub, predicate):
    end = time.monotonic() + 12
    while time.monotonic() < end:
        hub.tick()
        if predicate():
            return
        time.sleep(0.02)
    raise TimeoutError("replication did not converge")


def test_failover_migration_restart(tmp_path):
    folder = tmp_path
    config = folder / "layout.json"
    database = folder / "journal.db"
    with ExitStack() as stack:

        def node(service, address="127.0.0.1:0", lifetime=stack):
            server, port = serve(service, address)
            lifetime.callback(service.close)
            lifetime.callback(lambda: server.stop(0).wait())
            return f"127.0.0.1:{port}"

        def replica(name):
            return Replica(folder / f"{name}.db", "corpus.txt")

        def start_gateway(lifetime):
            hub = Managed(database, config)
            addr = node(hub, lifetime=lifetime)
            client = rpc.SearchStub(lifetime.enter_context(grpc.insecure_channel(addr)))
            wait(hub, hub.ready)
            return hub, client

        first = stack.enter_context(ExitStack())
        primary = node(replica("primary"), lifetime=first)
        backup = node(replica("backup"))
        config.write_text(
            json.dumps({"generation": "blue", "groups": {"east": [primary, backup]}})
        )
        gateway = stack.enter_context(ExitStack())
        hub, client = start_gateway(gateway)

        def put(i):
            client.Upsert(
                pb.Document(id=str(i), text=f"river bridge district{i}"), timeout=5
            )

        def query():
            hits = client.Find(pb.Query(text="bridge", k=100), timeout=4).hits
            return [hit.id for hit in hits]

        for i in range(30):
            put(i)
        wait(hub, lambda: all(m.pos == 30 for m in members(hub.shards)))
        before = query()
        first.close()
        assert query() == before
        put(30)
        node(replica("primary"), primary)
        wait(hub, lambda: all(m.pos == 31 for m in members(hub.shards)))

        groups = {
            name: [node(replica(f"{name}{i}")) for i in range(2)]
            for name in ("west", "east")
        }
        config.write_text(json.dumps({"generation": "green", "groups": groups}))
        hub.reload()
        for i in range(31, 40):
            put(i)
        expected = query()
        wait(hub, lambda: hub.spec["generation"] == "green")
        assert query() == expected
        assert len(expected) == 40
        gateway.close()
        hub, client = start_gateway(stack)
        assert query() == expected
        assert set(expected) == set(map(str, range(40)))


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

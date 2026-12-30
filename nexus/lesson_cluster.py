"""Live replication, recovery, migration under writes, and coordinator restart."""

import json
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path

import grpc

from nexus import api_pb2 as pb
from nexus import api_pb2_grpc as rpc
from nexus.managed import Managed, members
from nexus.replica import Replica
from nexus.server import serve


def wait(hub, predicate):
    end = time.monotonic() + 12
    while time.monotonic() < end:
        hub.tick()
        if predicate():
            return
        time.sleep(0.02)
    raise TimeoutError("replication did not converge")


def demo(folder):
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
        if query() != before:
            raise AssertionError("failover changed results")
        put(30)
        print("Primary stopped. Secondary accepted write 31.")
        node(replica("primary"), primary)
        wait(hub, lambda: all(m.pos == 31 for m in members(hub.shards)))
        print("Recovered primary caught up to 31.")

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
        if query() != expected or len(expected) != 40:
            raise AssertionError("migration changed results")
        print("Online migration: one group -> two groups, 40 documents.")
        gateway.close()
        hub, client = start_gateway(stack)
        if query() != expected:
            raise AssertionError("restart changed results")
        print("Journal restart: identical ranking.")
        return expected


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as root:
        demo(Path(root))

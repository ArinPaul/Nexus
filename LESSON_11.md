# Lesson 11 · Replication and automatic shard failover

In [Lesson 5](LESSON_05.md), one failed shard made an entire search unavailable. A managed group adds a second copy of the same logical shard. Every public search still asks for one answer per group. Counting every copy would double the corpus size and corrupt BM25.

## 1. Run the fault drill

The first command regenerates the Apply RPC. The second creates temporary SQLite files and independent gRPC endpoints inside one Python process. It stops a preferred replica, writes through the remaining one, brings the first back, migrates to two groups and restarts the gateway. Lesson 13 repeats the outage with real containers and mutual TLS.

```sh
make proto
.venv/bin/python -m nexus.lesson_cluster
.venv/bin/python -m pytest -q tests/test_managed.py
```

```text
Primary stopped. Secondary accepted write 31.
Recovered primary caught up to 31.
Online migration: one group -> two groups, 40 documents.
Journal restart: identical ranking.
```

A connection error in the log during this test is expected. The term primary here means the preferred read target. One coordinator owns all writes. There is no leader election between shard processes.

## 2. Trace one update

```text
client → gateway → SQLite event 31
                    ├─ east1 ... offline
                    ├─ east2 ... applies document and records 31
                    ├─ west1 ... records 31 with an empty batch
                    └─ west2 ... records 31 with an empty batch
gateway → Ack once at least one member per group reaches 31
```

The journal is authoritative. A write acknowledgement means a durable local journal entry and at least one current copy in each group. Other replicas can be catching up. A timeout after journal commit may still result in an applied write. Keep document IDs stable and reconcile before issuing a conflicting write. This design has no consensus quorum or automatic gateway takeover. Back up the journal and avoid running independent writers against copied journals.

Each worker reads up to eight events. The owner receives the body. Every group advances its global position, even across entries owned by another group. A zero-position Apply probes current progress. A stream identifies a particular journal, generation, placement layout and group. This prevents a new generation from accidentally reading the wrong partition's database.

### [nexus/api.proto](nexus/api.proto)

**Line 40**  Apply is internal and carries a previous position, a target position and the filtered documents. The reply reports committed progress and model identity.

```proto
service Partition {
  rpc Apply(Batch) returns (Progress);
  rpc Put(Document) returns (Ack);
  rpc Describe(Query) returns (Stats);
  rpc Rank(Plan) returns (Results);
  rpc Prefix(Query) returns (Words);
}

// A managed replica commits a filtered batch and its watermark together.
message Batch {
  string stream = 1;
  uint64 previous = 2;
  uint64 position = 3;
  repeated Document docs = 4;
}
message Progress {
  uint64 position = 1;
  string model = 2;
}
```

## 3. Commit and fence the replica

Fencing here means checking the requested stream and position under the same lock as the read. A stale copy cannot satisfy a request just because its port accepts connections.

### [nexus/replica.py](nexus/replica.py)

**Line 1**  Open the shard and read its persistent progress. A nonempty standalone database lacks the journal history needed to identify its generation. Use fresh databases for managed mode.

```python
"""A shard owned by exactly one generation of one write journal."""

import grpc

from nexus import api_pb2 as pb
from nexus.server import Shard, validate


class Replica(Shard):
    def __init__(self, *args):
        super().__init__(*args)
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS watermark(stream TEXT, pos INTEGER)"
        )
        row = self.db.execute("SELECT stream,pos FROM watermark").fetchone()
        if not row and self.index.length:
            self.close()
            raise ValueError("replicas require a new or previously managed database")
        self.stream, self.position = row or ("", 0)
        self.healthy = True
```

**Line 22**  Block direct writes. Bind a fresh replica to the first valid stream and reject other streams. A failed index mutation makes the instance unavailable until a restart rebuilds memory.

```python
    def Put(self, doc, ctx):
        ctx.abort(grpc.StatusCode.PERMISSION_DENIED, "use the managed coordinator")

    def Apply(self, batch, ctx):
        if not batch.stream:
            ctx.abort(grpc.StatusCode.INVALID_ARGUMENT, "stream required")
        with self.lock:
            if not self.healthy:
                ctx.abort(grpc.StatusCode.UNAVAILABLE, "restart to rebuild index")
            if self.stream and self.stream != batch.stream:
                ctx.abort(grpc.StatusCode.FAILED_PRECONDITION, "wrong replica stream")
            if not self.stream:
                with self.db:
                    self.db.execute(
                        "INSERT INTO watermark VALUES (?,0)", (batch.stream,)
                    )
                self.stream = batch.stream
```

**Line 39**  Ignore batches at or behind the committed position. Reject gaps before applying a newer batch. Validate and embed first, commit the upserts and watermark in one transaction, then update the index under the lock. A replay following a lost reply is idempotent.

```python
            if batch.position > self.position:
                if batch.previous != self.position:
                    ctx.abort(grpc.StatusCode.ABORTED, "gap in stream")
                prepared = []
                for doc in batch.docs:
                    counts = validate(ctx, doc)
                    prepared.append(
                        (doc.id, counts, self.index.embed(counts, doc.text))
                    )
                with self.db:
                    self.db.executemany(
                        "INSERT OR REPLACE INTO docs VALUES (?,?)",
                        [(d.id, d.text) for d in batch.docs],
                    )
                    self.db.execute("UPDATE watermark SET pos=?", (batch.position,))
                # A failed in-memory mutation must never expose a half-applied batch.
                self.healthy = False
                for key, counts, vector in prepared:
                    self.index.put(key, counts, vector=vector)
                self.position = batch.position
                self.healthy = True
            return pb.Progress(position=self.position, model=self.index.model.version)
```

**Line 62**  Each Describe, Rank and Prefix call must carry the exact metadata expected by this replica. A position mismatch returns UNAVAILABLE and the group can try a different member.

```python
    def check_read(self, ctx):
        metadata = dict(ctx.invocation_metadata())
        if (
            not self.healthy
            or metadata.get("nexus-stream") != self.stream
            or metadata.get("nexus-position") != str(self.position)
        ):
            ctx.abort(grpc.StatusCode.UNAVAILABLE, "replica not at requested position")
```

## 4. Route, replicate and read

The following is the first half of the actual gateway. [Lesson 12](LESSON_12.md) continues with the journal, write admission and generation switch.

### [nexus/managed.py](nexus/managed.py)

**Line 1**  For each key, compare deterministic hashes of the key and the stable logical group names. Choose the highest score. Two physical endpoints for one logical name have the same ownership.

```python
"""Single-writer journal, ordered replica replay and online generation changes."""

import fcntl
import hashlib
import json
import logging
import re
import sqlite3
import threading
import uuid
from pathlib import Path
from time import monotonic

import grpc

from nexus import api_pb2 as pb
from nexus import api_pb2_grpc as rpc
from nexus import metrics, transport
from nexus.server import Coordinator, validate

LOG = logging.getLogger(__name__)


def owner(key, members):
    def score(member):
        return hashlib.blake2b(f"{key}\0{member}".encode(), digest_size=16).digest()

    return max(members, key=score)
```

**Line 31**  Read a JSON layout. Check bounded names, at least two endpoints per group, and unique addresses. Distinct addresses still need independent storage and separate failure domains.

```python
def topology(path):
    spec = json.loads(Path(path).read_text())
    groups = spec["groups"]
    if not isinstance(groups, dict) or not groups:
        raise ValueError("expected named groups")
    for name in [spec["generation"], *groups]:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name):
            raise ValueError("invalid generation or group")
    endpoints = set()
    for targets in groups.values():
        if not isinstance(targets, list) or len(targets) < 2:
            raise ValueError("each group needs at least two dedicated replicas")
        for target in targets:
            if not isinstance(target, str) or not target or target in endpoints:
                raise ValueError("invalid or duplicate address")
            endpoints.add(target)
    return spec
```

**Line 50**  Give each member its own long-lived channel and background thread. Position −1 means unconfirmed. Labels identify infrastructure, never user queries.

```python
class Member:
    def __init__(self, group, address, tls):
        self.group = group
        self.address = address
        self.channel = transport.channel(address, tls)
        self.stub = rpc.PartitionStub(self.channel)
        self.pos = -1
        self.model = None
        self.stop = False
        self.thread = threading.Thread(target=self.replay, daemon=True)
        self.lag = metrics.LAG.labels(group.stream, address)
```

**Line 62**  Use the gateway condition to serialize journal access. When caught up, wake on new entries or after one second for a probe. Release the lock before doing network I/O.

```python
    def replay(self):
        group = self.group
        hub = group.hub
        while True:
            with hub.changed:
                if self.stop:
                    return
                self.lag.set(hub.epoch - self.pos)
                if self.pos == hub.epoch:
                    hub.changed.wait_for(
                        lambda: self.stop or self.pos != hub.epoch, timeout=1
                    )
                    if self.stop:
                        return
                rows = []
                if 0 <= self.pos < hub.epoch:
                    rows = hub.db.execute(
                        "SELECT seq,id,body FROM events WHERE seq>? ORDER BY seq LIMIT 8",
                        (self.pos,),
                    ).fetchall()
```

**Line 82**  Filter the rows by rendezvous owner, call Apply and notify waiters when progress changes. A network failure makes the replica ineligible. The worker probes again and resumes from the committed position.

```python
            batch = pb.Batch(stream=group.stream)
            if rows:
                batch.previous = self.pos
                batch.position = rows[-1][0]
                for _, key, text in rows:
                    if owner(key, group.names) == group.name:
                        batch.docs.add(id=key, text=text)
            try:
                reply = self.stub.Apply(batch, timeout=4)
                with hub.changed:
                    if reply.position > hub.epoch:
                        raise ValueError("replica ahead of journal")
                    self.model = reply.model
                    if self.pos != reply.position:
                        self.pos = reply.position
                        hub.changed.notify_all()
            except (grpc.RpcError, ValueError) as exc:
                with hub.changed:
                    if self.pos != -1:
                        LOG.warning("replica unavailable %s: %s", group.stream, exc)
                    self.pos = -1
                    if not self.stop:
                        hub.changed.wait(timeout=0.25)
```

**Line 107**  Construct the stream identity. The addresses are part of the layout digest. Keep the same address when restarting a failed replica. Use a fresh generation for a new layout.

```python
class Group:
    def __init__(self, hub, spec, name):
        self.hub, self.name = hub, name
        self.names = tuple(spec["groups"])
        layout = hashlib.sha256(
            json.dumps(spec["groups"], sort_keys=True).encode()
        ).hexdigest()[:16]
        self.stream = f"{hub.identity}/{spec['generation']}/{layout}/{name}"
        self.members = [Member(self, addr, hub.tls) for addr in spec["groups"][name]]
```

**Line 117**  Filter members by both position and model. Try them in configured order. Divide the remaining time among available choices and retry only transport availability or deadline failures. A group with no current member cannot contribute a valid answer.

```python
    def read(self, method, request, timeout):
        end = monotonic() + timeout
        with self.hub.changed:
            pos = self.hub.epoch
            ready = [
                m for m in self.members if m.pos == pos and m.model == self.hub.model
            ]
        if not ready:
            raise Behind()
        meta = (("nexus-stream", self.stream), ("nexus-position", str(pos)))
        for i, member in enumerate(ready):
            try:
                if member is not self.members[0]:
                    metrics.FAILOVERS.inc()
                budget = max(0.001, (end - monotonic()) / (len(ready) - i))
                return getattr(member.stub, method)(
                    request, timeout=budget, metadata=meta
                )
            except grpc.RpcError as exc:
                if exc.code() not in (
                    grpc.StatusCode.UNAVAILABLE,
                    grpc.StatusCode.DEADLINE_EXCEEDED,
                ) or i + 1 == len(ready):
                    raise
```

**Line 142**  Expose the same three methods as a PartitionStub so the coordinator can reuse scatter-gather. Flatten member lists only for lifecycle management.

```python
    def Describe(self, request, timeout):
        return self.read("Describe", request, timeout)

    def Rank(self, request, timeout):
        return self.read("Rank", request, timeout)

    def Prefix(self, request, timeout):
        return self.read("Prefix", request, timeout)


class Behind(Exception):
    pass


def members(groups):
    return [m for g in groups for m in g.members]
```

## 5. Exercise the failure path

### [nexus/lesson_cluster.py](nexus/lesson_cluster.py)

**Line 1**  Poll for the observed condition instead of sleeping for an assumed catch-up duration. The gateway's usual server loop calls tick in a separate process.

```python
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
```

**Line 28**  Register shutdown callbacks on an ExitStack. Reverse cleanup order stops RPCs before closing databases. Separate lifetime stacks let us remove a node while other services continue.

```python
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
```

**Line 49**  Create two replicas and a one-group blue layout. The nested functions refer to the current client so a later gateway restart uses the new channel.

```python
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
```

**Line 67**  Wait for both copies to reach 30. Take the preferred service offline and compare the complete ID order. Write one more item, restart the same address and verify both copies reach 31.

```python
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
```

**Line 80**  Add four new endpoints, stage green and issue nine more writes. Compare results before and after promotion, then restart from the durable journal and compare again.

```python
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
```

**Trade-off.** Every member scans the journal and computes the owner for every event. Reads can use another current copy, but ingestion and replay are bounded by one gateway, its disk and the slowest group that has no other up-to-date copy. The retained event history grows with writes. There is no log compaction yet.

# Lesson 12 · Online resharding and journal recovery

## 1. Understand the two layouts

The route function in the original local launcher still uses modulo placement. The optional managed gateway uses rendezvous ownership and a persistent routing generation. Switching a legacy dataset requires a deliberate export and reindex. Do not point --replica at a legacy database.

During an online change, the current generation continues serving. A separate generation tails the same journal. An update received during backfill is recorded once, then both sets of workers evaluate ownership using their own layouts. Promotion requires every candidate member to report the current position and pinned model. The coordinator checks this under the write lock and commits the active layout to SQLite before swapping the in-memory group list.

## 2. Rehearse before using another layout

```sh
.venv/bin/python -m nexus.lesson_cluster
.venv/bin/python -m pytest -q tests/test_managed.py
```

The exercise uses 40 records, including nine inserted after staging. Inspect [the drill code](nexus/lesson_cluster.py) or the annotated version in Lesson 11. It intentionally uses fresh stores and the same model on each side.

## 3. Operational sequence for a managed gateway

1. Retain a verified journal snapshot, the current topology and its certificate configuration. Provision entirely fresh endpoints with independent empty databases, the same model and compatible trust roots. Budget storage and computation for both generations during replay.
2. Prepare a complete JSON file of the same shape as [deploy/layout.json](deploy/layout.json). Pick a new generation name. Use stable logical group names for retained partitions. Every physical address must differ from the active addresses. The included development certificates cover only the four example DNS names. Issue appropriate certificates before adding new names.
3. Replace the desired JSON atomically on the same filesystem. Send SIGHUP to the managed gateway. The example below assumes you already provisioned those new endpoints and staged a valid file named layout.next.json. Skip it for the self-contained drill.

```sh
mv deploy/layout.next.json deploy/layout.json
docker compose -f compose.managed.yaml kill -s SIGHUP gateway
curl -fsS http://127.0.0.1:19100/metrics | grep -E 'nexus_(replica_lag|cutovers_total|ready)'
```

4. Observe the cutover counter and replica lag. Confirm representative queries, recent document updates and corpus counts. Keep the old storage until verification completes. The gateway drains its channels but never destroys old volumes.
5. Before promotion, restoring the active file and sending SIGHUP cancels staging. After promotion, roll forward with another complete generation. Reusing an old layout exactly requires its original intact journal lineage and catch-up. Never roll a live journal back in place. A failed reload logs an error. Correct the file before a restart.

## 4. Inspect the gateway controls

### [nexus/managed.py](nexus/managed.py)

**Line 160**  Take an exclusive local file lock for the life of the gateway. SQLite stores every event, the journal UUID, the active layout and the pinned model. On restart the stored active layout wins. A changed desired file stages a migration. This lock is local to a filesystem and cannot elect a new gateway across hosts.

```python
class Managed(Coordinator):
    def __init__(self, journal, config, tls=None):
        spec = topology(config)
        self.config, self.tls = config, tls
        self.guard = Path(str(journal) + ".lock").open("a")  # noqa: SIM115
        try:
            fcntl.flock(self.guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.guard.close()
            raise
        super().__init__([])
        self.changed = threading.Condition(self.write_lock)
        self.db = sqlite3.connect(journal, check_same_thread=False)
        self.db.executescript("""
        PRAGMA journal_mode=WAL;
        PRAGMA synchronous=FULL;
        CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY,id TEXT,body TEXT);
        CREATE TABLE IF NOT EXISTS state(id TEXT,active TEXT, model TEXT);
        """)
        row = self.db.execute("SELECT * FROM state").fetchone()
        if not row:
            with self.db:
                self.db.execute(
                    "INSERT INTO state VALUES(?,?,NULL)",
                    (uuid.uuid4().hex, json.dumps(spec)),
                )
            row = self.db.execute("SELECT * FROM state").fetchone()
        self.identity, stored, self.model = row
        self.spec = json.loads(stored)
        self.epoch = self.db.execute(
            "SELECT coalesce(max(seq),0) FROM events"
        ).fetchone()[0]
        self.pending = None
        self.retired = []
        self.readers = self.waiting_writers = 0
        self.shards = self.launch(self.spec)
        try:
            self.reload()
        except Exception:
            self.close()
            raise
```

**Line 202**  Start one worker per member. A new configuration must use a new name and dedicated addresses. Registration and cancellation happen under a condition lock shared with journal writes.

```python
    def launch(self, spec):
        groups = [Group(self, spec, name) for name in sorted(spec["groups"])]
        for member in members(groups):
            member.thread.start()
        return groups

    def reload(self):
        spec = topology(self.config)
        with self.changed:
            if spec == self.spec:
                if self.pending:
                    self.retired.extend(self.pending[1])
                    self.pending = None
                return
            if self.pending:
                raise ValueError("migration already active")
            current = {a for group in self.spec["groups"].values() for a in group}
            if spec["generation"] == self.spec["generation"] or any(
                current.intersection(group) for group in spec["groups"].values()
            ):
                raise ValueError("use a new generation with fresh dedicated addresses")
            self.pending = (spec, self.launch(spec))
```

**Line 225**  Update readiness, wait for readers to drain before reclaiming old channels, pin a compatible model and compare all candidate progress. Persist the new active layout inside a transaction. The public coordinator stays running.

```python
    def tick(self):
        with self.changed:
            metrics.READY.set(int(bool(self.ready())))
            draining = []
            if not self.readers and self.retired:
                draining, self.retired = self.retired, []
        if draining:
            self.shutdown_groups(draining)
        with self.changed:
            if not self.model:
                versions = {
                    m.model for m in members(self.shards) if m.pos == self.epoch
                }
                if len(versions) == 1 and all(
                    any(m.pos == self.epoch for m in g.members) for g in self.shards
                ):
                    self.model = versions.pop()
                    with self.db:
                        self.db.execute("UPDATE state SET model=?", (self.model,))
                    self.changed.notify_all()
            if not self.pending:
                return
            spec, groups = self.pending
            if not self.model or not all(
                m.pos == self.epoch and m.model == self.model for m in members(groups)
            ):
                return
            with self.db:
                self.db.execute("UPDATE state SET active=?", (json.dumps(spec),))
            self.retired.extend(self.shards)
            self.spec, self.shards, self.pending = spec, groups, None
            metrics.CUTOVERS.inc()
            LOG.info("active generation %s", spec["generation"])
```

**Line 259**  A current member in each logical group is required. Empty or mismatched groups fail closed.

```python
    def ready(self):
        return self.model and all(
            any(m.pos == self.epoch and m.model == self.model for m in group.members)
            for group in self.shards
        )
```

**Line 265**  Validate each document, wait for existing reads, append one durable event, notify workers and wait for at least one member per group. The lock is released during condition waits, allowing workers and other writers to advance.

```python
    def Upsert(self, doc, ctx):
        validate(ctx, doc)
        end = monotonic() + min(ctx.time_remaining(), 4)
        with self.changed:
            if not self.model:
                ctx.abort(grpc.StatusCode.UNAVAILABLE, "initializing replicas")
            self.waiting_writers += 1
            try:
                if not self.changed.wait_for(
                    lambda: not self.readers, max(0, end - monotonic())
                ):
                    ctx.abort(grpc.StatusCode.DEADLINE_EXCEEDED, "waiting for readers")
            finally:
                self.waiting_writers -= 1
                self.changed.notify_all()
            with self.db:
                cursor = self.db.execute(
                    "INSERT INTO events(id,body) VALUES(?,?)", (doc.id, doc.text)
                )
            self.epoch = cursor.lastrowid
            position = self.epoch
            self.changed.notify_all()
            while not all(
                any(m.pos >= position and m.model == self.model for m in group.members)
                for group in self.shards
            ):
                left = end - monotonic()
                if left <= 0:
                    ctx.abort(
                        grpc.StatusCode.DEADLINE_EXCEEDED,
                        "journaled, replication pending",
                    )
                self.changed.wait(left)
        return pb.Ack()
```

**Line 300**  A new search waits behind pending writers. Readers share a stable position and are counted across both BM25 rounds. Earlier writes must be visible first. A long read can delay writes, and repeated writes can delay reads.

```python
    def read(self, operation, query, ctx):
        with self.changed:
            if not self.changed.wait_for(
                lambda: not self.waiting_writers and self.ready(),
                timeout=min(2, ctx.time_remaining()),
            ):
                ctx.abort(grpc.StatusCode.UNAVAILABLE, "waiting for current replicas")
            self.readers += 1
        try:
            return operation(query, ctx)
        finally:
            with self.changed:
                self.readers -= 1
                self.changed.notify_all()

    def Find(self, q, ctx):
        return self.read(super().Find, q, ctx)

    def Suggest(self, q, ctx):
        return self.read(super().Suggest, q, ctx)

    def call(self, ctx, method, req, end, shards=None):
        try:
            return super().call(ctx, method, req, end, shards)
        except Behind:
            ctx.abort(grpc.StatusCode.UNAVAILABLE, "no current replica for a partition")
```

**Line 327**  Signal workers to stop, close their channels, join their threads, and release the journal and lock. Closing a retired generation never deletes its data.

```python
    def shutdown_groups(self, groups):
        with self.changed:
            for m in members(groups):
                m.stop = True
            self.changed.notify_all()
        for m in members(groups):
            m.channel.close()
            m.thread.join()
            metrics.LAG.remove(m.group.stream, m.address)

    def close(self):
        super().close()
        self.shutdown_groups(
            self.shards + self.retired + (self.pending[1] if self.pending else [])
        )
        self.db.close()
        self.guard.close()
```

## 5. Save a verified snapshot

The following command is for a local managed gateway whose --journal path is data/gateway.db. Substitute the actual journal path and choose an unused destination on the same backup filesystem. For the managed Docker example the journal lives in the gateway's named volume. The second command creates a snapshot there, and the third exports it to a new local path. Run the native or the Docker procedure appropriate to your setup.

```sh
.venv/bin/python -m nexus.snapshot data/gateway.db data/gateway-backup.db
docker compose -f compose.managed.yaml exec gateway python -B -m nexus.snapshot /data/gateway.db /data/saved.db
docker compose -f compose.managed.yaml cp gateway:/data/saved.db ./gateway-backup.db
```

Keep snapshots private. They contain the full text and update history. Move the verified copy to durable independent storage. For cold recovery, isolate the old gateway, restore to a fresh directory and provision empty replicas on the original logical endpoints in a separate network. Match the saved model, credentials, topology and service names. Start only one gateway and verify complete replay and search results before allowing traffic. A snapshot cannot recover events written after its captured position. The tests cover snapshot integrity and gateway restart separately. Rehearse disaster recovery for your own infrastructure.

### [nexus/snapshot.py](nexus/snapshot.py)

**Line 1**  Use a read-only URI for the live input. The destination directory must exist.

```python
"""Publish a verified, consistent backup of the managed journal for cold recovery."""

import argparse
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
```

**Line 11**  SQLite's online backup API copies a consistent database including committed WAL contents. Validate SQLite integrity, check state and verify there are no gaps in the integer sequence. Convert the copy to a self-contained database.

```python
def snapshot(journal, destination):
    uri = journal.resolve().as_uri() + "?mode=ro"
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        copy = Path(tmp) / "snapshot.db"
        with (
            closing(sqlite3.connect(uri, uri=True)) as source,
            closing(sqlite3.connect(copy)) as db,
        ):
            source.backup(db, pages=256)
            if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("backup failed integrity check")
            if not db.execute("SELECT id,active,model FROM state").fetchone():
                raise ValueError("uninitialized journal")
            count, position = db.execute(
                "SELECT count(*),coalesce(max(seq),0) FROM events"
            ).fetchone()
            if count != position:
                raise ValueError("unexpected journal gap")
            db.execute("PRAGMA journal_mode=DELETE")
```

**Line 30**  Make the staging file owner-readable and writable. Hard linking into the same filesystem atomically publishes the completed file and rejects an existing destination. The temporary name is then cleaned up.

```python
        copy.chmod(0o600)
        os.link(copy, destination)
    return position


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("journal", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    print("Saved through event", snapshot(args.journal, args.destination))
```

### [tests/test_managed.py](tests/test_managed.py)

**Line 1**  The tests cover failover and restart, stale or out-of-order requests, duplicate addresses, the single writer lock, backup contents and refusing to open a managed store in standalone mode.

```python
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
```

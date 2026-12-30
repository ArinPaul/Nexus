# Lesson 7 · Persistence, concurrent writes and recovery

When a shard exits, its dictionaries and trie disappear. Can a new process reconstruct them? Here we use the real Shard storage class directly to isolate disk behavior. The exercise creates two temporary SQLite files and leaves the local and Docker databases alone.

```sh
.venv/bin/python -m nexus.lesson_recovery
.venv/bin/python -m pytest -q tests/test_lesson_recovery.py
```

## 1. Trace the write path

Read the initialization and Put methods from [server.py](nexus/server.py).

```python
class Shard(rpc.PartitionServicer):
    def __init__(self, database, corpus):
        self.lock = threading.Lock()
        self.index = Index(Model(corpus))
        self.db = sqlite3.connect(database, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS docs(id TEXT PRIMARY KEY, body TEXT NOT NULL)"
        )
        for key, body in self.db.execute("SELECT id, body FROM docs"):
            self.index.put(key, prepare(body))

    def Put(self, doc, ctx):
        counts = validate(ctx, doc)
        with self.lock:
            try:
                with self.db:
                    self.db.execute(
                        "INSERT OR REPLACE INTO docs VALUES (?,?)", (doc.id, doc.text)
                    )
            except sqlite3.Error:
                logging.getLogger(__name__).exception("write failed")
                ctx.abort(grpc.StatusCode.INTERNAL, "storage failure")
            self.index.put(doc.id, counts)
        return pb.Ack()
```

* Threads share one connection. check_same_thread=False permits cross-thread use. The explicit lock serializes access to the database and in-memory index. A lock around a shard protects only that process.
* WAL enables the SQLite write-ahead log. FULL requests synchronous durability at commit. The docs table stores the document ID as a primary key and its original body. Tokenization, postings, autocomplete branches and vectors are rebuilt by replaying rows before serving traffic. Startup work therefore grows with the collection.
* Validate and count terms before acquiring the lock. Bind the values through SQL placeholders. INSERT OR REPLACE gives an existing ID a new body. Leaving the database context commits the transaction on success or rolls back on error.
* Update memory after the commit. Successful writes return Ack. A rejected database write leaves the old index intact. A process exit after commit and before acknowledgement can leave a caller uncertain, so reconcile the ID before retrying potentially conflicting changes.
* Threads submit 40 independent writes. Completion order can vary. Per-shard serialization sacrifices throughput to keep this example understandable. The regular coordinator also has a write lock and epoch counter as explained in [Lesson 5](LESSON_05.md).

## 2. Predict what survives

Forty documents contain three tokens each. We wait for the workers, back up the live connection, replace one body with two tokens, close the shard, then open the backup and live database separately. The restored copy should preserve 120 tokens. The live database should contain 120 − 3 + 2 = 119.

```text
                  documents  car postings  tokens
Restored backup          40            40     120
Restarted live           40            39     119
```

Reopening each file exercises the same startup code. A backup is useful only if it can be restored and its contents checked. This is a clean restart drill, not a simulated power loss.

## 3. Understand the boundaries

The helper holds the shard lock while copying and checking integrity, so writes and searches pause. It refuses to replace an existing path. A failed backup can leave an incomplete destination. Use a fresh path and verify success before relying on it. This exercise removes its files at exit. For a real multi-shard backup, coordinate a write pause, preserve the shard ordering and corpus version, verify every copy, and rehearse the restore in isolation. There is no automatic cross-shard snapshot or failover here.

## Walk through the [complete program](nexus/lesson_recovery.py)

**Line 1**  Use contextlib.closing for objects with a close method. A SQLite connection's transaction context alone does not close the file.

```python
"""Exercise concurrent writes, SQLite backup and restart in temporary storage."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from nexus import api_pb2 as pb
from nexus.server import Shard
```

**Line 13**  Reserve an unused destination with exclusive binary creation. Acquire the same lock used by Put, copy through SQLite's backup API and inspect all integrity_check rows. Accept only the single ok result.

```python
def backup(shard, destination):
    # Exclusive creation protects any existing backup from replacement.
    with Path(destination).open("xb"):
        pass
    with shard.lock, closing(sqlite3.connect(destination)) as copy:
        shard.db.backup(copy)
        if copy.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise RuntimeError("Backup integrity check failed")
```

**Line 23**  Construct a fresh Shard for each file. Return document count, number of IDs in the car posting and total token count. closing releases the connection even on exceptions.

```python
def inspect(path):
    with closing(Shard(path, "corpus.txt")) as shard:
        index = shard.index
        return len(index.length), len(index.postings.get("car", {})), index.total
```

**Line 29**  Start four workers and consume map so worker exceptions propagate before backup. Put runs directly with valid documents. The None context in this demo assumes the success path. Real requests carry a gRPC context. Replace ID 0 only after the snapshot finishes.

```python
def run(folder):
    live = folder / "live.db"
    snapshot = folder / "snapshot.db"
    with closing(Shard(live, "corpus.txt")) as shard:

        def write(i):
            shard.Put(pb.Document(id=str(i), text=f"car road item{i}"), None)

        with ThreadPoolExecutor(max_workers=4) as workers:
            list(workers.map(write, range(40)))
        backup(shard, snapshot)
        shard.Put(pb.Document(id="0", text="python compiler"), None)
    return inspect(snapshot), inspect(live)
```

**Line 44**  Use temporary storage, print a labeled table and let the context remove only this run's files.

```python
def main():
    with TemporaryDirectory() as folder:
        before, after = run(Path(folder))
        print("                  documents  car postings  tokens")
        for name, values in [("Restored backup", before), ("Restarted live", after)]:
            print(f"{name:17} {values[0]:9} {values[1]:13} {values[2]:7}")


if __name__ == "__main__":
    main()
```

## Read the [tests](tests/test_lesson_recovery.py)

The four tests check restored counts, overwrite protection, a read-only SQLite error and a simulated epoch change. The last test forces a write counter change after the first Describe. The coordinator must discard stale counts and issue Describe again before Rank. The test uses a simulated call function for precise timing.

```python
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
```

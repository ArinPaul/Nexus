# Lesson 5 · Distributed sharding and search coordination

**Can splitting an index change the winner?** With the five fruit documents from [Lesson 2](LESSON_02.md), a search for apple should put A first. A naive distributed implementation puts E first. Reproduce the mistake, then follow the actual Nexus coordinator as it restores the expected order.

## 1. Start the experiment

From the repository root, run each command separately. The first regenerates the [gRPC bindings from Lesson 4](LESSON_04.md). Each lesson command runs an independent experiment.

```sh
make proto
.venv/bin/python -m nexus.lesson_sharding apple -k 1
.venv/bin/python -m nexus.lesson_sharding
.venv/bin/python -m nexus.lesson_sharding mango
```

The lesson launches three separate server processes on free loopback ports. They run on one machine and communicate over gRPC. A temporary folder holds two SQLite databases. The exercise stops only its own second shard, verifies the failure response, closes the remaining processes and removes the temporary databases. The normal local and Docker data directories are untouched.

### Recorded run for apple with k = 1

```text
A -> shard 0  apple apple banana
B -> shard 0  apple orange
C -> shard 1  banana orange orange
D -> shard 0  apple pear plum
E -> shard 1  apple pear plum peach
0: N=3 tokens=8 df={'apple': 3}
1: N=2 tokens=7 df={'apple': 1}
global: N=5 tokens=15 df={'apple': 4}
Local shard 0: A=0.177370
Local shard 1: E=0.654875
Local merge: E=0.654875
Global shard 0: A=0.395563
Global shard 1: E=0.253160
Global merge: A=0.395563
Coordinator: A=0.395563
Verified against the global merge and a single index.
Shard 1 stopped: UNAVAILABLE (no partial response)
```

Read the two merge lines first. Local means each shard used its own statistics. Global means every shard received the same collection statistics. The demo calls internal APIs directly to show both calculations, then independently sends an ordinary Find request to the real coordinator. The coordinator always uses global scoring.

## 2. Decide where each document lives

Sharding splits the documents into disjoint groups. Each group owns an inverted index, a trie, vectors and a persistent document store. Replication would maintain additional copies for recovery. This version has one copy per ID.

```text
Lesson client
      │ Upsert / Find
      ▼
Coordinator
      ├── shard 0  A, B, D  → first.db
      └── shard 1  C, E     → second.db
```

Here is the routing function in [server.py](nexus/server.py).

```python
def route(key, size):
    return (
        int.from_bytes(hashlib.blake2b(key.encode(), digest_size=8).digest(), "big")
        % size
    )
```

1. Encode the document ID as UTF-8. The body can change without changing the ID.
2. BLAKE2b produces eight digest bytes. An explicit hash makes the mapping reproducible across separate Python processes.
3. Interpret the bytes as one unsigned integer with the most significant byte first.
4. Take the remainder after division by the number of shards. With two shards, even integers select 0 and odd integers select 1.

You can reproduce the table in the project Python interpreter.

```python
from nexus.server import route

for key in "ABCDE":
    print(key, route(key, 2), route(key, 3))
```

| ID | Text | Two shards | Three shards |
|---|---|---:|---:|
| A | apple apple banana | 0 | 1 |
| B | apple orange | 0 | 1 |
| C | banana orange orange | 1 | 2 |
| D | apple pear plum | 0 | 2 |
| E | apple pear plum peach | 1 | 2 |

All five IDs move in this small example. That is a property of this sample, not a general migration rate. A small collection can also leave a shard empty. Keep the count and ordered list of addresses stable with existing data. Changing either requires migration or reindexing. Nexus currently uses modulo routing and has no automatic rebalancing.

### Follow one write

```python
    def Upsert(self, doc, ctx):
        validate(ctx, doc)
        target = self.shards[route(doc.id, len(self.shards))]
        end = monotonic() + 3
        with self.write_lock:
            self.epoch += 1
            return self.call(ctx, "Put", doc, end, [target])[0]
```

Validation rejects bad input. The selected target is a generated PartitionStub. The deadline is an absolute time measured on a monotonic clock. The lock serializes writes through this coordinator. The epoch counter changes at the beginning of a write so a concurrent search can detect it. Passing a one-element target list makes just one Put call. The first response is the acknowledgement.

## 3. See why the wrong document wins

The [BM25 formula](LESSON_02.md) uses document frequency df, document count N and average document length. The two partitions see different subsets of the collection.

| Scope | N | Tokens | Mean length | Apple df | Apple IDF |
|---|---:|---:|---:|---:|---:|
| Shard 0 | 3 | 8 | 2.6667 | 3 | ln(4 / 3.5) ≈ 0.133531 |
| Shard 1 | 2 | 7 | 3.5000 | 1 | ln(3 / 1.5) ≈ 0.693147 |
| Whole index | 5 | 15 | 3.0000 | 4 | ln(6 / 4.5) ≈ 0.287682 |

On shard 0, apple appears everywhere. On shard 1, only E contains it. This makes the local IDF on shard 1 more than five times that on shard 0. Even though A contains apple twice, E wins the naive merge.

Add the counts and divide once. Averaging the two means would weight shards equally even though they contain different document counts.

```text
global average = (8 + 7) / (3 + 2) = 3
global IDF     = ln(6 / 4.5) ≈ 0.287682
A length 3, tf 2 → 0.287682 × 4.4 / 3.2 ≈ 0.395563
E length 4, tf 1 → 0.287682 × 2.2 / 2.5 ≈ 0.253160
```

With one common scale, A wins as in the single index. BM25 values are meaningful for ordering documents under the same query and statistics.

## 4. Scatter and gather in two rounds

```text
Coordinator              Shard 0                 Shard 1
     │── Describe ───────────►│                       │
     │── Describe ───────────────────────────────────►│
     │◄── local counts ───────│                       │
     │◄── local counts ───────────────────────────────│
     │   sum counts           │                       │
     │── Rank(global stats) ─►│                       │
     │── Rank(global stats) ──────────────────────────►│
     │◄── best k ─────────────│                       │
     │◄── best k ─────────────────────────────────────│
     │   merge candidates     │                       │
```

Within each round, the coordinator can call both shards at once. Round two depends on the complete first round. The response order in this diagram is illustrative. Here is the coordinator's setup and parallel call helper.

```python
class Coordinator(rpc.SearchServicer):
    def __init__(self, targets):
        if len(set(targets)) != len(targets):
            raise ValueError("duplicate shard address")
        self.channels = [grpc.insecure_channel(t) for t in targets]
        self.shards = [rpc.PartitionStub(ch) for ch in self.channels]
        self.pool = ThreadPoolExecutor(max_workers=32)
        self.write_lock = threading.Lock()
        self.epoch = 0

    def call(self, ctx, method, req, end, shards=None):
        def invoke(shard):
            remaining = min(ctx.time_remaining(), end - monotonic())
            if remaining <= 0:
                raise TimeoutError
            return getattr(shard, method)(req, timeout=remaining)

        try:
            return list(self.pool.map(invoke, shards or self.shards))
        except TimeoutError:
            ctx.abort(grpc.StatusCode.DEADLINE_EXCEEDED, "query budget exhausted")
        except grpc.RpcError as exc:
            ctx.abort(exc.code(), "partition " + method + " failed")
```

* One channel and stub per target are reused. A worker pool with 32 threads bounds outgoing work. The worker count limits how many calls can overlap.
* invoke computes the remaining budget when the worker starts. min prevents the child call from outliving the smaller budget. getattr selects the required stub method by name.
* pool.map schedules the calls and produces responses in input order. Converting to a list waits for the round. A slow shard can delay the entire search.
* A timeout or a gRPC error stops the public operation. Under normal conditions a nonempty two-shard search makes four internal RPCs. With S shards that is 2S calls per attempt.

### Read the actual Find method

```python
    def Find(self, q, ctx):
        validate(ctx, q)
        end = monotonic() + 3
        # Detect writes between the two rounds without serializing reads.
        for _ in range(3):
            with self.write_lock:
                start = self.epoch
            parts = self.call(ctx, "Describe", q, end)
            if len({s.model for s in parts}) != 1:
                ctx.abort(
                    grpc.StatusCode.FAILED_PRECONDITION, "inconsistent training corpora"
                )
            stats = pb.Stats()
            for part in parts:
                stats.count += part.count
                stats.tokens += part.tokens
                for term, df in part.df.items():
                    stats.df[term] += df
            if start != self.epoch:
                continue
            # A write could populate an empty index before Rank.
            if not stats.count:
                return pb.Results()
            groups = self.call(ctx, "Rank", pb.Plan(query=q, stats=stats), end)
            if start == self.epoch:
                return pb.Results(
                    hits=heapq.nsmallest(
                        q.k, (h for group in groups for h in group.hits), key=order
                    )
                )
        ctx.abort(grpc.StatusCode.ABORTED, "concurrent updates, retry")
```

1. Validate the query, set a three-second budget and record the epoch under the write lock.
2. Describe returns the local document count, token count, query-specific document frequencies and training corpus digest. Reject inconsistent corpus digests.
3. Sum counts. The document frequencies are additive because each document belongs to just one partition.
4. If a write changed the epoch, restart the attempt. An empty collection can return immediately.
5. Send the same Plan to every shard. Each ranks only its own documents.
6. Check the epoch again and merge the hits. If writes keep interfering, abort after three attempts. This check is local to a single coordinator. It is not a distributed transaction or a guarantee against writes that finish after an RPC timeout.

## 5. Merge the top k

Here is the recorded default run for apple banana with k = 3.

```text
A -> shard 0  apple apple banana
B -> shard 0  apple orange
C -> shard 1  banana orange orange
D -> shard 0  apple pear plum
E -> shard 1  apple pear plum peach
0: N=3 tokens=8 df={'apple': 3, 'banana': 1}
1: N=2 tokens=7 df={'apple': 1, 'banana': 1}
global: N=5 tokens=15 df={'apple': 4, 'banana': 2}
Local shard 0: A=1.110483  B=0.148744  D=0.127035
Local shard 1: C=0.736170  E=0.654875
Local merge: A=1.110483  C=0.736170  E=0.654875
Global shard 0: A=1.271032  B=0.333106  D=0.287682
Global shard 1: C=0.875469  E=0.253160
Global merge: A=1.271032  C=0.875469  B=0.333106
Coordinator: A=1.271032  C=0.875469  B=0.333106
Verified against the global merge and a single index.
Shard 1 stopped: UNAVAILABLE (no partial response)
```

The local merge promotes E above B. The global merge restores A, C, B. The coordinator uses this ordering key from [index.py](nexus/index.py).

```python
def order(hit):
    return (-hit.score, hit.id)
```

Negating the score puts higher scores first when heapq.nsmallest selects the smallest keys. Equal scores are resolved by ascending ID.

**Why can each shard send only k hits?** Any omitted document already has at least k documents ahead of it on its own shard. Those documents also outrank it globally if every shard uses the same scoring function, statistics and tie-break rule. This proof requires disjoint document IDs. For S shards the coordinator receives at most S × k hits. Heap selection takes at most O(S × k × log(k + 1)) comparison work. The RPC responses themselves are retained while merging.

## 6. Distinguish zero matches from an outage

This is the final portion of the recorded mango run.

```text
Global shard 1: (none)
Global merge: (none)
Coordinator: (none)
Verified against the global merge and a single index.
Shard 1 stopped: UNAVAILABLE (no partial response)
```

With both servers available, no document contains mango. After the second shard stops, the coordinator cannot verify the collection. A missing shard could hide a match and would also change the global statistics. The exercise expects UNAVAILABLE for this deliberate shutdown. Other failures, such as a slow shard, may instead produce DEADLINE_EXCEEDED. The current architecture has no replica to take over.

## 7. Build the demonstration line by line

The following blocks form the entire [lesson module](nexus/lesson_sharding.py). The program reuses the process launcher from [bench.py](nexus/bench.py).

```python
def start(stack, *args):
    proc = subprocess.Popen(
        [sys.executable, "-m", "nexus.server", "--listen", "127.0.0.1:0", *args],
        stdout=subprocess.PIPE,
        text=True,
    )
    stack.callback(proc.wait)
    stack.callback(proc.terminate)
    line = proc.stdout.readline()
    if not line:
        raise RuntimeError("server failed to start")
    return "127.0.0.1:" + line.split()[-1]
```

The launcher uses the current Python interpreter, asks the operating system for a free local port and reads the server's startup line. ExitStack runs registered cleanup callbacks in reverse order, so terminate runs before wait. The launcher relies on the startup line and has no explicit startup timeout.

**Lines 1–15**  Import the CLI parser, cleanup helpers, gRPC bindings and existing engine code. DOCUMENTS is exactly the collection used in Lesson 2.

```python
"""Trace global BM25 scoring on a disposable two-shard gRPC cluster."""

import argparse
from contextlib import ExitStack
from tempfile import TemporaryDirectory

import grpc

from nexus import api_pb2 as pb
from nexus import api_pb2_grpc as rpc
from nexus.bench import start
from nexus.index import Index, order, prepare
from nexus.lesson_bm25 import DOCUMENTS
from nexus.model import Model
from nexus.server import route
```

**Lines 18–29**  Build a fresh Stats message. Missing numeric map entries start at zero. Sum counts and format each result to six decimals for inspection. An empty list gets a visible marker.

```python
def combine(parts):
    total = pb.Stats()
    for part in parts:
        total.count += part.count
        total.tokens += part.tokens
        for word, count in part.df.items():
            total.df[word] += count
    return total


def scores(hits):
    return "  ".join(f"{hit.id}={hit.score:.6f}" for hit in hits) or "(none)"
```

**Lines 32–41**  Pair each shard with its statistics. strict=True detects mismatched list lengths. Rank each partition, flatten the hits, sort and keep the first k. This diagnostic replay uses sequential calls and a full sort for clarity. The real coordinator uses its parallel helper and heap selection.

```python
def replay(label, query, shards, statistics):
    candidates = []
    for i, (shard, stats) in enumerate(zip(shards, statistics, strict=True)):
        plan = pb.Plan(query=query, stats=stats)
        hits = shard.Rank(plan, timeout=4).hits
        print(f"{label} shard {i}: {scores(hits)}")
        candidates.extend(hits)
    best = sorted(candidates, key=order)[: query.k]
    print(f"{label} merge: {scores(best)}")
    return best
```

**Lines 44–55**  Write through the public API and mirror each document in a single in-memory reference. The routing print uses the same deterministic function as the coordinator. Describe reads the actual counts over gRPC. Sort the map for stable output.

```python
def trace(client, shards, query):
    reference = Index(Model("corpus.txt"))
    for key, text in DOCUMENTS.items():
        client.Upsert(pb.Document(id=key, text=text), timeout=4)
        reference.put(key, prepare(text))
        print(f"{key} -> shard {route(key, len(shards))}  {text}")

    parts = [shard.Describe(query, timeout=4) for shard in shards]
    total = combine(parts)
    for name, stats in [*enumerate(parts), ("global", total)]:
        df = dict(sorted(stats.df.items()))
        print(f"{name}: N={stats.count} tokens={stats.tokens} df={df}")
```

**Lines 57–66**  Replay local scoring, then supply the same global statistics to both shards. Run the real coordinator independently. Compare the complete ordered hits, including the unrounded scores, against both the reference and the manually merged global result.

```python
    # Replay the two scoring choices on the same read-only collection.
    replay("Local", query, shards, parts)
    best = replay("Global", query, shards, [total] * len(shards))
    actual = client.Find(query, timeout=4)
    expected = reference.rank(query, reference.stats(query.text))
    if list(actual.hits) != expected or list(actual.hits) != best:
        raise AssertionError("Coordinator, global merge and single index disagree")
    print(f"Coordinator: {scores(actual.hits)}")
    print("Verified against the global merge and a single index.")
    return actual
```

**Lines 69–81**  Open temporary storage. Start the second shard under its own nested ExitStack so we can stop it separately. Connect a SearchStub to the coordinator and PartitionStubs to the diagnostic endpoints. Register every channel for cleanup.

```python
def run(query):
    with TemporaryDirectory() as folder, ExitStack() as stack:
        first = start(stack, "--db", f"{folder}/first.db")
        second_server = stack.enter_context(ExitStack())
        second = start(second_server, "--db", f"{folder}/second.db")
        gateway = start(stack, "--shards", first, second)

        def connect(target):
            return stack.enter_context(grpc.insecure_channel(target))

        client = rpc.SearchStub(connect(gateway))
        shards = [rpc.PartitionStub(connect(addr)) for addr in (first, second)]
        result = trace(client, shards, query)
```

**Lines 83–92**  Closing the nested stack stops and waits for shard 1 only. Repeat Find, check the status, and fail loudly if a partial response succeeds. Return the earlier healthy response to the test. The outer stack closes channels and processes before the temporary directory disappears.

```python
        second_server.close()
        try:
            client.Find(query, timeout=4)
        except grpc.RpcError as exc:
            if exc.code() != grpc.StatusCode.UNAVAILABLE:
                raise
            print("Shard 1 stopped: UNAVAILABLE (no partial response)")
        else:
            raise AssertionError("Search succeeded with a missing shard")
        return result
```

**Lines 95–110**  Parse the optional query and limit, enforce the same size limits as the service, and validate tokens before launching any process. The main guard enables importing the lesson without starting servers.

```python
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("query", nargs="?", default="apple banana")
    parser.add_argument("-k", type=int, default=3)
    args = parser.parse_args()
    if not 1 <= args.k <= 100 or len(args.query) > 512:
        parser.error("use k from 1 to 100 and at most 512 characters")
    try:
        prepare(args.query)
    except ValueError as exc:
        parser.error(str(exc))
    run(pb.Query(text=args.query, k=args.k))


if __name__ == "__main__":
    main()
```

## 8. Test the claims

```sh
.venv/bin/python -m pytest -q tests/test_lesson_sharding.py
make check
```

The [four tests](tests/test_lesson_sharding.py) check different properties.

1. Pin the expected placements for both shard counts so accidental routing changes are visible.
2. Check aggregation against the known five-document collection.
3. Give the real coordinator two simulated shard handlers. A two-party barrier lets neither handler proceed until both enter. A sequential implementation would time out. Reuse the barrier for Rank and verify both workers see a combined frequency of two. This tests concurrent scheduling without timing a performance benchmark.
4. Launch the real processes, assert the IDs and scores, and confirm the expected failed request. The separate helper checks exact equality before any rounding.

```python
from threading import Barrier
from types import SimpleNamespace

import pytest

from nexus import api_pb2 as pb
from nexus.lesson_bm25 import DOCUMENTS
from nexus.lesson_sharding import combine, run
from nexus.server import Coordinator, route


def test_fixed_topology():
    assert [route(key, 2) for key in DOCUMENTS] == [0, 0, 1, 0, 1]
    assert [route(key, 3) for key in DOCUMENTS] == [1, 1, 2, 2, 2]


def test_global_statistics():
    left = pb.Stats(count=3, tokens=8, df={"apple": 3, "banana": 1})
    right = pb.Stats(count=2, tokens=7, df={"apple": 1, "banana": 1})
    assert combine([left, right]) == pb.Stats(
        count=5, tokens=15, df={"apple": 4, "banana": 2}
    )


def test_parallel_rounds():
    rendezvous = Barrier(2, timeout=2)

    def describe(query, timeout):
        rendezvous.wait()
        return pb.Stats(count=1, tokens=1, df={"apple": 1})

    def rank(plan, timeout):
        rendezvous.wait()
        assert plan.stats.df["apple"] == 2
        return pb.Results()

    coordinator = Coordinator([])
    coordinator.shards = [
        SimpleNamespace(Describe=describe, Rank=rank) for _ in range(2)
    ]
    try:
        context = SimpleNamespace(time_remaining=lambda: 4)
        coordinator.Find(pb.Query(text="apple", k=1), context)
    finally:
        coordinator.close()


def test_live_ranking_and_outage(capsys):
    result = run(pb.Query(text="apple banana", k=3))
    assert [hit.id for hit in result.hits] == ["A", "C", "B"]
    assert [hit.score for hit in result.hits] == pytest.approx(
        [1.271032, 0.875469, 0.333106], abs=1e-6
    )
    output = capsys.readouterr().out
    assert "Local merge: A=1.110483  C=0.736170  E=0.654875" in output
    assert "Shard 1 stopped: UNAVAILABLE" in output
```

## Exercise

Predict which documents can match banana alone. Then run the following command.

```sh
.venv/bin/python -m nexus.lesson_sharding banana -k 1
```

<details>
<summary>Reveal the tie-break</summary>

A and C both contain one banana and each has length three. With shared statistics both score approximately 0.875469. A wins because its ID sorts before C. The same tie-break rule must apply on every shard and at the coordinator.

</details>

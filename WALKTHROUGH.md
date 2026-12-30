# Build Nexus from an empty folder

This is a snapshot of the first implementation. Read each paragraph, then its code. Consecutive blocks for the same file belong together. The [runbook](README.md) has the commands for running the finished project. All paths here are relative to the repository root.

## First steps

I checked the empty folder with `ls -la` and checked Git with `git status -sb`. I checked the compiler and gRPC tools before the language change. No C++ files were created. Here is how to create the same layout in a new empty folder. Skip these initialization commands in the existing workspace.

```sh
git init -b main
mkdir -p nexus tests .github/workflows
touch nexus/__init__.py
/opt/anaconda3/bin/python -m venv .venv
.venv/bin/python -m pip install grpcio grpcio-tools numpy pytest ruff
.venv/bin/python -m pip freeze > requirements.txt
```

Git creates a local history on main. The directories separate application code, tests and automation. The empty __init__.py marks a Python package. The explicit interpreter selects Python 3.13 on this machine. The venv directory contains a separate interpreter and package installation. Pip downloaded the libraries after a sandbox DNS failure. Freeze records direct and indirect dependencies. To reproduce this exact version use the checked-in requirements with `make setup` instead of installing the latest versions.

## [.gitignore](.gitignore)

**Line 1**  Keep environments, caches, local databases, generated files and environment variables out of commits.

```text
.venv/
__pycache__/
.pytest_cache/
.ruff_cache/
data/
nexus/api_pb2*.py
.env
.DS_Store
```

## [requirements.txt](requirements.txt)

**Line 1**  grpcio transports calls. grpcio-tools compiles schemas. Protobuf encodes messages. NumPy supplies linear algebra. Pytest runs tests and Ruff checks code style. The remaining packages support those tools.

```text
grpcio==1.86.1
grpcio-tools==1.86.1
iniconfig==2.3.1
numpy==2.6.0
packaging==26.4
pluggy==1.7.0
protobuf==7.37.1
Pygments==2.21.1
pytest==9.2.0
ruff==0.17.8
typing_extensions==4.16.0
```

## [nexus/api.proto](nexus/api.proto)

**Line 1**  Define the data before the servers. Each number identifies a field on the wire. Keep it stable when renaming fields. A repeated field becomes a sequence. Ack is an empty success response. A Hit includes the components so you can explain a result.

```proto
syntax = "proto3";
package nexus;

message Document {
  string id = 1;
  string text = 2;
}
message Ack {}
message Query {
  string text = 1;
  uint32 k = 2;
  double semantic_weight = 3;
}
message Hit {
  string id = 1;
  double score = 2;
  double bm25 = 3;
  double cosine = 4;
}
message Results { repeated Hit hits = 1; }
message Words { repeated string terms = 1; }
```

**Line 23**  A client sees three unary RPCs. Each accepts one message and returns one response.

```proto
service Search {
  rpc Upsert(Document) returns (Ack);
  rpc Find(Query) returns (Results);
  rpc Suggest(Query) returns (Words);
}
```

**Line 29**  Each shard reports its document count, token total and the document frequency of each requested word. Plan bundles the original query and combined counts. This lets workers rank using a shared scale.

```proto
// Internal RPCs let every shard use identical collection statistics.
message Stats {
  uint64 count = 1;
  uint64 tokens = 2;
  map<string,uint64> df = 3;
  string model = 4;
}
message Plan {
  Query query = 1;
  Stats stats = 2;
}
service Partition {
  rpc Put(Document) returns (Ack);
  rpc Describe(Query) returns (Stats);
  rpc Rank(Plan) returns (Results);
  rpc Prefix(Query) returns (Words);
}
```

## [Makefile](Makefile)

**Line 1**  PY points Make at the isolated interpreter. Phony targets are commands. Setup installs dependencies, then proto compiles the schema. The -I flag selects the import root. The two outputs are [message classes](nexus/api_pb2.py) and [RPC stubs and base classes](nexus/api_pb2_grpc.py). Generate these locally with make proto. Test regenerates them before pytest. Check runs lint and format verification on human-written Python.

```makefile
PY = .venv/bin/python
.PHONY: setup proto test check
setup:
	python3 -m venv .venv
	$(PY) -m pip install -r requirements.txt
	$(MAKE) proto

proto:
	$(PY) -m grpc_tools.protoc -I. --python_out=. --grpc_python_out=. nexus/api.proto

test: proto
	$(PY) -m pytest -q

check: test
	.venv/bin/ruff check nexus tests --extend-exclude 'api_pb2*.py'
	.venv/bin/ruff format --check nexus tests --extend-exclude 'api_pb2*.py'
```

## [corpus.txt](corpus.txt)

**Line 1**  Each row is a training example. Vehicle, programming and retrieval terms co-occur in different groups. These examples teach associations. Only documents sent by Upsert become searchable.

```text
car automobile road vehicle engine
automobile vehicle highway transport
car road driver transport
vehicle motor highway engine
python programming software code
software development program compiler
python language code compiler
programming language developer software
search indexing retrieval document
inverted index search ranking
document retrieval query ranking
search query engine index
```

## [nexus/model.py](nexus/model.py)

**Line 1**  Case folding makes CAR and car equivalent. The regular expression keeps runs of Unicode word characters, including digits and underscores. Punctuation splits words.

```python
"""Learn a common latent space from one training document per line."""

import hashlib
import re
from collections import Counter
from pathlib import Path

import numpy as np


def tokenize(text):
    return re.findall(r"\w+", text.casefold())
```

**Line 15**  Read the training file once. A digest identifies the bytes so the coordinator can reject mixed training files. Counter stores term frequencies. Sorting the vocabulary gives the same column order on every shard.

```python
class Model:
    def __init__(self, path):
        raw = Path(path).read_bytes()
        self.version = hashlib.sha256(raw).hexdigest()
        rows = [Counter(tokenize(line)) for line in raw.decode().splitlines()]
        words = sorted(set().union(*rows))
        if not words:
            raise ValueError("empty training vocabulary")
        # Dense SVD is intended for small training sets.
        if len(rows) * len(words) > 5_000_000:
            raise ValueError("training matrix too large")
```

**Line 26**  Each matrix row is one document. Give rarer columns a larger inverse document frequency. SVD finds directions of variation. Keep three directions, transpose them and apply the IDF weights so each vocabulary term maps to a short vector. Dense memory use motivates the size guard.

```python
        matrix = np.array([[row[w] for w in words] for row in rows], dtype=float)
        idf = 1 + np.log((1 + len(rows)) / (1 + (matrix > 0).sum(axis=0)))
        _, _, vt = np.linalg.svd(matrix * idf, full_matrices=False)
        self.basis = dict(zip(words, vt[:3].T * idf[:, None]))
        self.dim = min(3, len(vt))
```

**Line 32**  Sum vectors according to word counts. Divide by length to make a dot product equal cosine similarity for nonzero vectors. Unknown words add nothing. The fallback divisor leaves an all-zero vector unchanged.

```python
    def encode(self, terms):
        vector = np.zeros(self.dim)
        for word, count in Counter(terms).items():
            if word in self.basis:
                vector += count * self.basis[word]
        return vector / (np.linalg.norm(vector) or 1)
```

## [nexus/index.py](nexus/index.py)

**Line 1**  A trie stores one character per edge. A terminal flag distinguishes a complete word from a prefix.

```python
"""One shard's in-memory search structures."""

import heapq
import math
from collections import Counter, defaultdict

from nexus import api_pb2 as pb
from nexus.model import tokenize


class Trie:
    def __init__(self):
        self.children = {}
        self.terminal = False
```

**Line 16**  Walk from the root and create a child when missing. Adding sea and search shares three edges.

```python
    def add(self, word):
        node = self
        for c in word:
            node = node.children.setdefault(c, Trie())
        node.terminal = True
```

**Line 22**  Remember each parent as you descend. Clear the final flag and prune empty nodes backwards. Stop as soon as a longer word or another terminal still needs that branch.

```python
    def discard(self, word):
        node, path = self, []
        for c in word:
            path.append((node, c))
            node = node.children[c]
        node.terminal = False
        for parent, c in reversed(path):
            if node.terminal or node.children:
                break
            del parent.children[c]
            node = parent
```

**Line 34**  Walk the prefix. Missing edge means no suggestions. A stack removes its last entry first, so pushing children in reverse alphabetical order visits the smallest next. Stop at k.

```python
    def suggest(self, prefix, k):
        node = self
        for c in prefix:
            if c not in node.children:
                return []
            node = node.children[c]
        stack, words = [(prefix, node)], []
        while stack and len(words) < k:
            word, node = stack.pop()
            if node.terminal:
                words.append(word)
            for c in sorted(node.children, reverse=True):
                stack.append((word + c, node.children[c]))
        return words
```

**Line 50**  Reject empty or unusually long terms. The sort key uses a negative score to put high scores first. IDs break ties reproducibly.

```python
def prepare(text):
    terms = tokenize(text)
    if not terms or max(map(len, terms)) > 128:
        raise ValueError("expected words of 1 to 128 characters")
    return Counter(terms)


def order(hit):
    return (-hit.score, hit.id)
```

**Line 61**  The inverted index maps word to document ID to frequency. The forward map reverses this lookup for updates. Lengths and total tokens make average length cheap.

```python
class Index:
    def __init__(self, model):
        self.model = model
        self.postings = defaultdict(dict)
        self.forward = {}
        self.length = {}
        self.total = 0
        self.trie = Trie()
        self.vectors = {}
```

**Line 71**  Subtract the old length and delete obsolete postings. A word leaves the trie only when its last posting disappears. Record the new frequencies, length and embedding. For document A containing “car car road”, car maps to A with frequency 2 and the length is 3.

```python
    def put(self, key, counts):
        # Remove old contributions before replacing an existing ID.
        self.total -= self.length.get(key, 0)
        for term in self.forward.get(key, ()):
            posting = self.postings[term]
            del posting[key]
            if not posting:
                del self.postings[term]
                self.trie.discard(term)
        self.forward[key] = counts
        self.length[key] = sum(counts.values())
        self.total += self.length[key]
        self.vectors[key] = self.model.encode(counts)
        for term, tf in counts.items():
            if term not in self.postings:
                self.trie.add(term)
            self.postings[term][key] = tf
```

**Line 89**  The number of IDs in a posting gives document frequency. Count a repeated query word only once for lexical scoring.

```python
    def stats(self, text):
        return pb.Stats(
            count=len(self.length),
            tokens=self.total,
            df={t: len(self.postings.get(t, ())) for t in set(tokenize(text))},
            model=self.model.version,
        )
```

**Line 97**  BM25 rewards repeated terms with diminishing returns. k1 controls saturation and b controls document length normalization. For two documents of length 2 with car twice in only one, IDF is ln(2), norm is 1 and the score is ln(2) × 4.4 / 3.2 ≈ 0.953. Only matching postings are traversed.

```python
    def rank(self, q, stats):
        scores = defaultdict(float)
        avg = stats.tokens / max(stats.count, 1)
        k1, b = 1.2, 0.75
        terms = prepare(q.text)
        for term in terms:
            df = stats.df[term]
            idf = math.log1p((stats.count - df + 0.5) / (df + 0.5))
            for key, tf in self.postings.get(term, {}).items():
                norm = 1 - b + b * self.length[key] / avg
                scores[key] += idf * tf * (1 + k1) / (tf + k1 * norm)
```

**Line 109**  At weight zero return raw BM25. Otherwise visit all vectors so an exact word match is optional. Divide lexical score by one plus itself to put it below one. Clip negative cosine to zero and interpolate. If only cosine contributes, weight 0.6 and similarity 0.99985 yield about 0.59991. The generator streams positive hits into a bounded top-k selection.

```python
        weight = q.semantic_weight
        vector = self.model.encode(terms)
        # A semantic match may have no lexical overlap.
        candidates = self.vectors if weight else scores

        def hits():
            for key in candidates:
                lexical = scores.get(key, 0.0)
                cosine = float(vector @ self.vectors[key]) if weight else 0.0
                score = lexical
                if weight:
                    score = (1 - weight) * lexical / (1 + lexical) + weight * max(
                        0, cosine
                    )
                if score > 1e-10:
                    yield pb.Hit(id=key, score=score, bm25=lexical, cosine=cosine)

        return heapq.nsmallest(q.k, hits(), key=order)
```

## [nexus/server.py](nexus/server.py)

**Line 1**  The server combines Python threads, SQLite, generated RPC classes and our index. A monotonic clock tracks elapsed time even if wall time changes.

```python
"""Run a persistent partition or a stateless search coordinator."""

import argparse
import hashlib
import heapq
import logging
import signal
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from time import monotonic

import grpc

from nexus import api_pb2 as pb
from nexus import api_pb2_grpc as rpc
from nexus.index import Index, order, prepare
from nexus.model import Model
```

**Line 21**  Bound IDs, document size, query length, k and weight. The gRPC context converts invalid data to INVALID_ARGUMENT before a write.

```python
def validate(ctx, request):
    if isinstance(request, pb.Document):
        if not request.id.strip() or len(request.id) > 128 or len(request.text) > 65536:
            ctx.abort(grpc.StatusCode.INVALID_ARGUMENT, "invalid ID or document size")
    elif not (
        1 <= request.k <= 100
        and 0 <= request.semantic_weight <= 1
        and len(request.text) <= 512
    ):
        ctx.abort(
            grpc.StatusCode.INVALID_ARGUMENT,
            "check k, semantic weight and query length",
        )
    try:
        return prepare(request.text)
    except ValueError as exc:
        ctx.abort(grpc.StatusCode.INVALID_ARGUMENT, str(exc))
```

**Line 40**  Create one lock per shard. The lock protects the shared SQLite connection and the index. WAL journals changes and FULL requests durable commits. Replay the stored rows before accepting traffic.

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
```

**Line 53**  The database context commits on success and rolls back on an exception. Parameter placeholders keep document text separate from SQL. A persistent write precedes the in-memory update and the acknowledgement.

```python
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

**Line 67**  Each read takes the same lock. Describe counts terms, Rank scores documents, Prefix walks the trie. Close releases the database.

```python
    def Describe(self, q, ctx):
        with self.lock:
            return self.index.stats(q.text)

    def Rank(self, plan, ctx):
        validate(ctx, plan.query)
        with self.lock:
            return pb.Results(hits=self.index.rank(plan.query, plan.stats))

    def Prefix(self, q, ctx):
        with self.lock:
            return pb.Words(terms=self.index.trie.suggest(q.text.casefold(), q.k))

    def close(self):
        self.db.close()
```

**Line 84**  Hash bytes deterministically with BLAKE2b and take the remainder after dividing by shard count. Python’s built-in string hash can vary across processes.

```python
def route(key, size):
    return (
        int.from_bytes(hashlib.blake2b(key.encode(), digest_size=8).digest(), "big")
        % size
    )
```

**Line 91**  Reuse one gRPC channel per shard. A dedicated worker pool sends requests in parallel. The epoch is a counter that changes when a write begins.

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
```

**Line 101**  Give each remote call the smaller of the caller’s remaining budget and our deadline. Map schedules work for all selected shards. A remote error aborts the request so missing documents cannot silently change rankings.

```python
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

**Line 115**  Validate, route, and hold the write lock through the remote update. This simple serialization limits throughput.

```python
    def Upsert(self, doc, ctx):
        validate(ctx, doc)
        target = self.shards[route(doc.id, len(self.shards))]
        end = monotonic() + 3
        with self.write_lock:
            self.epoch += 1
            return self.call(ctx, "Put", doc, end, [target])[0]
```

**Line 123**  Take a snapshot of the write counter. Gather shard statistics and verify the corpus hashes. Sum totals and per-term frequencies. If a write intervened, try again.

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
```

**Line 146**  Ask all shards to rank with the combined counts. Return the best k from the union when the epoch still matches. Persistent contention returns ABORTED.

```python
            groups = self.call(ctx, "Rank", pb.Plan(query=q, stats=stats), end)
            if start == self.epoch:
                return pb.Results(
                    hits=heapq.nsmallest(
                        q.k, (h for group in groups for h in group.hits), key=order
                    )
                )
        ctx.abort(grpc.StatusCode.ABORTED, "concurrent updates, retry")
```

**Line 155**  For prefix suggestions merge through a set to deduplicate, sort, and truncate. Shut down outgoing workers before closing channels.

```python
    def Suggest(self, q, ctx):
        validate(ctx, q)
        groups = self.call(ctx, "Prefix", q, monotonic() + 3)
        return pb.Words(
            terms=sorted({t for group in groups for t in group.terms})[: q.k]
        )

    def close(self):
        self.pool.shutdown()
        for channel in self.channels:
            channel.close()
```

**Line 168**  Bound server concurrency and disable port sharing to catch collisions. Register the RPC service appropriate to the selected role. A port of zero lets tests ask the OS for a free port.

```python
def serve(service, address):
    server = grpc.server(
        ThreadPoolExecutor(max_workers=16),
        maximum_concurrent_rpcs=64,
        options=[("grpc.so_reuseport", 0)],
    )
    if isinstance(service, Shard):
        rpc.add_PartitionServicer_to_server(service, server)
    else:
        rpc.add_SearchServicer_to_server(service, server)
    port = server.add_insecure_port(address)
    server.start()
    return server, port
```

**Line 183**  Require either a database or a list of shards. Wait for a termination signal, give calls four seconds to finish, then release resources. The main guard prevents import-time startup.

```python
def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--listen", required=True)
    parser.add_argument("--corpus", default="corpus.txt")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--db")
    mode.add_argument("--shards", nargs="+")
    args = parser.parse_args()
    service = Shard(args.db, args.corpus) if args.db else Coordinator(args.shards)
    server, port = serve(service, args.listen)
    print(type(service).__name__, "listening on", port, flush=True)
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    stop.wait()
    server.stop(4).wait()
    service.close()


if __name__ == "__main__":
    main()
```

## [nexus/local.py](nexus/local.py)

**Line 1**  Create a durable folder. Build two shard commands and one coordinator command. A star expands the target list into separate arguments.

```python
"""Run three local processes. Stop only the children launched here."""

import signal
import subprocess
import sys
import time
from pathlib import Path


def main():
    Path("data").mkdir(exist_ok=True)
    targets = ["127.0.0.1:50052", "127.0.0.1:50053"]
    commands = [
        ["--listen", addr, "--db", f"data/{i}.db"] for i, addr in enumerate(targets)
    ]
    commands.append(["--listen", "127.0.0.1:50051", "--shards", *targets])
    children = []
```

**Line 19**  Use the same Python interpreter for all children. Check their status four times per second. Ctrl+C or SIGTERM enters cleanup, stopping the coordinator first.

```python
    def stop(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    try:
        for args in commands:
            children.append(
                subprocess.Popen([sys.executable, "-m", "nexus.server", *args])
            )
        while all(child.poll() is None for child in children):
            time.sleep(0.25)
        raise SystemExit("A service exited")
    except KeyboardInterrupt:
        pass
    finally:
        for child in reversed(children):
            if child.poll() is None:
                child.terminate()
            child.wait()


if __name__ == "__main__":
    main()
```

## [nexus/client.py](nexus/client.py)

**Line 1**  The CLI needs gRPC, the message types and a JSON printer.

```python
"""Command-line access to the public API."""

import argparse

import grpc
from google.protobuf.json_format import MessageToJson

from nexus import api_pb2 as pb
from nexus import api_pb2_grpc as rpc
```

**Line 12**  Argparse creates the put, find and suggest commands. Default to ten results and lexical ranking.

```python
def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", default="127.0.0.1:50051")
    commands = parser.add_subparsers(required=True, dest="action")
    put = commands.add_parser("put")
    put.add_argument("id")
    put.add_argument("text")
    for name in ("find", "suggest"):
        cmd = commands.add_parser(name)
        cmd.add_argument("text")
        cmd.add_argument("-k", type=int, default=10)
        if name == "find":
            cmd.add_argument("--weight", type=float, default=0)
    args = parser.parse_args()
```

**Line 26**  Open a channel for one command, build a typed request, and set a four-second timeout. Print JSON for hits and one line per suggestion. Surface invalid input and server errors through the CLI.

```python
    with grpc.insecure_channel(args.target) as ch:
        stub = rpc.SearchStub(ch)
        try:
            if args.action == "put":
                stub.Upsert(pb.Document(id=args.id, text=args.text), timeout=4)
                print("Indexed", args.id)
            elif args.action == "find":
                print(
                    MessageToJson(
                        stub.Find(
                            pb.Query(
                                text=args.text, k=args.k, semantic_weight=args.weight
                            ),
                            timeout=4,
                        )
                    )
                )
            else:
                print(
                    *stub.Suggest(pb.Query(text=args.text, k=args.k), timeout=4).terms,
                    sep="\n",
                )
        except (ValueError, grpc.RpcError) as exc:
            parser.error(str(exc))


if __name__ == "__main__":
    main()
```

## [tests/test_search.py](tests/test_search.py)

**Line 1**  Run make check. The first test compares with a hand-derived BM25 value using a floating-point tolerance.

```python
import math
from contextlib import contextmanager

import grpc
import pytest

from nexus import api_pb2 as pb
from nexus import api_pb2_grpc as rpc
from nexus.index import Index, prepare
from nexus.model import Model
from nexus.server import Coordinator, Shard, route, serve


def test_bm25():
    idx = Index(Model("corpus.txt"))
    idx.put("a", prepare("Car car"))
    idx.put("b", prepare("truck bus"))
    q = pb.Query(text="CAR", k=2)
    (hit,) = idx.rank(q, idx.stats(q.text))
    assert hit.score == pytest.approx(math.log(2) * 2 * 2.2 / 3.2)
```

**Line 23**  Replace a document. Check that a shared word survives, obsolete branches vanish and the token count is correct.

```python
def test_trie_update():
    idx = Index(Model("corpus.txt"))
    idx.put("x", prepare("sea search secret"))
    idx.put("y", prepare("search"))
    assert idx.trie.suggest("se", 2) == ["sea", "search"]
    idx.put("x", prepare("car"))
    assert idx.trie.suggest("se", 3) == ["search"]
    assert idx.total == 2
    assert idx.postings["search"] == {"y": 1}
```

**Line 34**  The context manager starts actual loopback gRPC servers inside the test process. Each test uses a private temporary directory. The finally block handles cleanup even if an assertion fails.

```python
@contextmanager
def cluster(path):
    running = []

    def start(service):
        server, port = serve(service, "127.0.0.1:0")
        running.append((server, service))
        return f"127.0.0.1:{port}"

    try:
        targets = [start(Shard(path / f"{i}.db", "corpus.txt")) for i in range(2)]
        with grpc.insecure_channel(start(Coordinator(targets))) as channel:
            yield rpc.SearchStub(channel), running
    finally:
        for server, service in reversed(running):
            server.stop(0).wait()
            service.close()
```

**Line 53**  Deliberately put different text on the two shards. Compare complete hits to a single reference index for lexical, hybrid and semantic modes. Check duplicate prefix removal.

```python
def test_distributed_parity(tmp_path):
    reference = Index(Model("corpus.txt"))
    with cluster(tmp_path) as (client, _):
        assert not client.Find(pb.Query(text="car", k=1), timeout=4).hits
        for i in range(20):
            key = str(i)
            text = "car road" if route(key, 2) == 0 else "programming code car car"
            reference.put(key, prepare(text))
            client.Upsert(pb.Document(id=key, text=text), timeout=4)
        assert {route(str(i), 2) for i in range(20)} == {0, 1}
        for weight in (0, 0.55, 1):
            q = pb.Query(text="road car", k=7, semantic_weight=weight)
            assert list(client.Find(q, timeout=4).hits) == reference.rank(
                q, reference.stats(q.text)
            )
        assert list(client.Suggest(pb.Query(text="C", k=4), timeout=4).terms) == [
            "car",
            "code",
        ]
```

**Line 74**  Close all servers and reopen the same databases. Verify old text vanished, and a related word appears only with semantic scoring.

```python
def test_restart_and_semantic_recall(tmp_path):
    with cluster(tmp_path) as (client, _):
        for text in ["python", "car"]:
            client.Upsert(pb.Document(id="1", text=text), timeout=4)
    with cluster(tmp_path) as (client, _):
        for term in ("python", "automobile"):
            assert not client.Find(pb.Query(text=term, k=1), timeout=4).hits
        q = pb.Query(text="automobile", k=1, semantic_weight=0.6)
        (hit,) = client.Find(q, timeout=4).hits
        assert hit.id == "1" and hit.bm25 == 0 and hit.cosine > 0.9
```

**Line 86**  Check invalid arguments and simulate an outage by stopping a shard. Expect an explicit unavailable status.

```python
def test_errors(tmp_path):
    with cluster(tmp_path) as (client, running):
        for q in [
            pb.Query(k=1),
            pb.Query(text="x", k=101),
            pb.Query(text="x", k=1, semantic_weight=-1),
        ]:
            with pytest.raises(grpc.RpcError) as error:
                client.Find(q, timeout=4)
            assert error.value.code() == grpc.StatusCode.INVALID_ARGUMENT
        running[0][0].stop(0).wait()
        with pytest.raises(grpc.RpcError) as error:
            client.Find(pb.Query(text="car", k=1), timeout=4)
        assert error.value.code() == grpc.StatusCode.UNAVAILABLE
```

## [nexus/bench.py](nexus/bench.py)

**Line 1**  Import timing, concurrency and subprocess utilities. NumPy computes percentiles.

```python
"""Repeatable closed-loop benchmark against disposable server processes."""

import argparse
import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from tempfile import TemporaryDirectory

import grpc
import numpy as np

from nexus import api_pb2 as pb
from nexus import api_pb2_grpc as rpc
```

**Line 19**  Start a server in a new process on a free port. Read its first output line. ExitStack runs callbacks in reverse order, so termination precedes waiting.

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

**Line 33**  Ingest a fixed mix of topics with unique IDs. Wall time includes acknowledged writes. Keep indexing separate from query timing.

```python
def run(client, args):
    topics = ["car road driver", "python code compiler", "search retrieval index"]
    queries = ["car", "python", "search", "automobile", "road vehicle", "software"]
    before = time.perf_counter()
    for i in range(args.docs):
        client.Upsert(
            pb.Document(id=str(i), text=f"{topics[i % 3]} topic{i % 47} item{i}"),
            timeout=4,
        )
    print(
        json.dumps(
            {
                "docs": args.docs,
                "shards": args.shards,
                "writes_per_second": round(
                    args.docs / (time.perf_counter() - before), 1
                ),
            }
        )
    )
```

**Line 53**  Use the same six queries for each weight. Bind weight at function definition, time each synchronous call in milliseconds, discard warmups and divide completed calls by wall time. p95 means 95 percent of samples are at or below that latency.

```python
    for weight in (0, 0.6):

        def request(i, weight=weight):
            q = pb.Query(text=queries[i % len(queries)], k=10, semantic_weight=weight)
            start = time.perf_counter()
            client.Find(q, timeout=4)
            return 1000 * (time.perf_counter() - start)

        with ThreadPoolExecutor(max_workers=args.clients) as pool:
            list(pool.map(request, range(30)))
            before = time.perf_counter()
            samples = list(pool.map(request, range(args.requests)))
            elapsed = time.perf_counter() - before
        print(
            json.dumps(
                {
                    "weight": weight,
                    "clients": args.clients,
                    "requests": len(samples),
                    "qps": round(len(samples) / elapsed, 1),
                    **{
                        f"p{p}_ms": round(float(np.percentile(samples, p)), 2)
                        for p in (50, 95, 99)
                    },
                }
            )
        )
```

**Line 82**  Parse positive counts. Create fresh storage and launch the selected number of shards plus the coordinator. Close channels and processes before removing temporary storage.

```python
def main():
    parser = argparse.ArgumentParser()
    for key, n in {"shards": 2, "docs": 1000, "requests": 600, "clients": 4}.items():
        parser.add_argument("--" + key, type=int, default=n)
    args = parser.parse_args()
    if min(vars(args).values()) < 1:
        parser.error("counts must be positive")
    with TemporaryDirectory() as folder, ExitStack() as stack:
        targets = [start(stack, "--db", f"{folder}/{i}.db") for i in range(args.shards)]
        target = start(stack, "--shards", *targets)
        with grpc.insecure_channel(target) as channel:
            run(rpc.SearchStub(channel), args)


if __name__ == "__main__":
    main()
```

## [.dockerignore](.dockerignore)

**Line 1**  Exclude everything by default. Allow application sources, schema, training corpus and dependency pins. Exclude local generated stubs and caches.

```text
*
!nexus/
!nexus/*.py
!nexus/api.proto
nexus/__pycache__/
nexus/api_pb2*.py
!requirements.txt
!corpus.txt
```

## [Dockerfile](Dockerfile)

**Line 1**  Start with Python, cache dependency installation separately from source changes, regenerate gRPC code inside Linux, give the unprivileged process a writable data directory and bind the listener inside the container.

```dockerfile
FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY nexus nexus
COPY corpus.txt .
RUN python -m grpc_tools.protoc -I. --python_out=. --grpc_python_out=. nexus/api.proto \
    && mkdir /data && chown 10001:10001 /data
USER 10001:10001
ENTRYPOINT ["python", "-B", "-m", "nexus.server", "--listen", "0.0.0.0:50051"]
```

## [compose.yaml](compose.yaml)

**Line 1**  Reuse a YAML anchor for the image and restart policy. Each shard owns a named volume. Docker DNS resolves service names. The coordinator probes search to exercise both dependencies.

```yaml
x-node: &node
  image: nexus-search:local
  build: .
  restart: on-failure:3

services:
  first:
    <<: *node
    command: ["--db", "/data/index.db"]
    volumes: ["first:/data"]
  second:
    <<: *node
    command: ["--db", "/data/index.db"]
    volumes: ["second:/data"]
  gateway:
    <<: *node
    command: ["--shards", "first:50051", "second:50051"]
    depends_on: [first, second]
    ports: ["127.0.0.1:50051:50051"]
    healthcheck:
      test: ["CMD", "python", "-m", "nexus.client", "find", "probe"]
      interval: 10s
      timeout: 5s
      retries: 3
volumes:
  first:
  second:
```

## [.github/workflows/check.yaml](.github/workflows/check.yaml)

**Line 1**  Push and pull requests trigger a read-only checkout on Linux. The job installs Python, runs the same checks, validates Compose, builds the image, waits for readiness, queries the gateway and tears down the stack even after failures. This runs remotely only after publication.

```yaml
name: Nexus checks
on: [push, pull_request]
permissions:
  contents: read
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.13"
      - run: make setup
      - run: make check
      - run: docker compose config --quiet
      - run: docker build -t nexus-search:local .
      - run: docker compose up -d --no-build --wait --wait-timeout 60
      - run: .venv/bin/python -m nexus.client find probe
      - if: always()
        run: docker compose down
```

## Verify the changes yourself

Run the following from the project directory. The first command regenerates the bindings and checks the code. The second lists files ignored by Git as well as tracked changes. The third shows the history. Use the benchmark and deployment commands in the [runbook](README.md) for the remaining experiments.

```sh
make check
git status --short --ignored
git log --oneline
```

During implementation I used Ruff to reorder imports and format Python, switched to a module-specific logger, and fixed a closure over the benchmark weight. The benchmark output in the runbook was measured after those changes.

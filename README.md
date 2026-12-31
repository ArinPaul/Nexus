# Nexus

[**Try the live demo**](https://arinpaul56-nexus-search.static.hf.space/#search) · [Quick start](#run-locally) · [Architecture](#architecture) · [Dataset](#how-we-built-the-dataset) · [Search quality](#search-quality) · [Benchmarks](#benchmarks) · [Deployment](docs/deployment.md)

Nexus is a distributed search engine written in Python. It ranks documents by keyword relevance and semantic similarity, completes prefixes as you type, and serves queries across replicated shards through a gRPC API.

[![Nexus dashboard showing browser search latency, document distribution across two shards, and recorded replica health](docs/images/dashboard.png)](https://arinpaul56-nexus-search.static.hf.space/#overview)

*The [interactive dashboard](https://arinpaul56-nexus-search.static.hf.space/#overview) measures search latency in your browser. Replica health comes from a recorded Nexus cluster run.*

Two questions drive the design. **How do you compare scores from different shards?** Nexus collects global term statistics before ranking. **How do you keep serving reads when a replica falls behind?** The managed gateway pins each query to the latest position available across all shard groups. Readers can keep using that snapshot while a newer write replicates.

In a [local snapshot-read benchmark](benchmarks/snapshot-load.json), Nexus sustained **2,067 mixed operations/s** with **19.07 ms p95 lexical search latency** across 100,000 synthetic documents and 24 clients. The [benchmark section](#benchmarks) describes the workload and its limits.

## Choose a way to explore Nexus

| Environment | What runs | What to try |
| --- | --- | --- |
| [Public demo](https://arinpaul56-nexus-search.static.hf.space/#search) | Browser search over 2,048 documents with precomputed MiniLM vectors | Search for `automobile` at weights 0 and 0.6. Inspect the BM25 and cosine components. |
| [Local dashboard](#interactive-dashboard) | A temporary gateway and four replica servers in one Python process | Stop a replica, write a document, and watch the replica catch up after restart. |
| [Standalone cluster](#run-locally) | Three processes with persistent SQLite stores | Follow a write and a distributed query from the CLI. |
| [Managed Compose cluster](docs/deployment.md#managed-cluster) | Separate gateway and replica containers with mutual TLS, MiniLM, FAISS, and optional monitoring | Inspect live replication lag and request latency in Grafana. |

The public demo measures work done in your browser. Replica health and failover there are recordings from isolated Nexus runs. The [browser implementation](deploy/static/browser.js) scans quantized vectors locally. The Python services support live model inference and approximate nearest-neighbor retrieval.

## Run locally

Use Python 3.13, Make, and OpenSSL with `req -addext` support on Linux or macOS. From the repository root, create an environment, install the base dependencies, generate the gRPC bindings, and launch the coordinator and shards.

```sh
python3.13 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
make proto
.venv/bin/python -m nexus.local
```

In a second terminal, run these commands from the repository root. The IDs place one document on each shard in the default two-shard layout.

```sh
.venv/bin/python -m nexus.client put travel "car road driver"
.venv/bin/python -m nexus.client put python "python language compiler"
.venv/bin/python -m nexus.client find car
.venv/bin/python -m nexus.client find automobile
.venv/bin/python -m nexus.client find automobile --weight 0.6 -k 1
.venv/bin/python -m nexus.client suggest c
```

With an initially empty cluster and the bundled model, expect these results.

| Request | Result | Why |
| --- | --- | --- |
| `find car` | `travel`, BM25 ≈ 0.6931 | One of two documents contains the term. |
| `find automobile` | No hits | Neither document contains the literal word. |
| `find automobile --weight 0.6 -k 1` | `travel`, score ≈ 0.5996 | The bundled model associates car and automobile through shared contexts. |
| `suggest c` | `car`, `compiler` | Each shard contributes one completion. |

The [launcher](nexus/local.py) uses loopback ports 50051–50053. Stop it with Ctrl+C. The documents persist in `data/0.db` and `data/1.db`, so previous writes can change the scores.

## Architecture

[Request flow and storage](docs/architecture.md) · [Indexing](#how-indexing-works) · [Distributed ranking](#how-distributed-search-works) · [Replication](#replication-failover-and-recovery) · [API](#api)

```mermaid
flowchart LR
    C[CLI or dashboard] -->|Search RPCs| G[Managed gateway]
    G -->|Commit writes| J[(SQLite journal)]
    G -->|Replicate and query| E
    G -->|Replicate and query| W
    subgraph E[East shard group]
        E1[East 1]
        E2[East 2]
    end
    subgraph W[West shard group]
        W1[West 1]
        W2[West 2]
    end
```

A **shard** owns a subset of document IDs. A **replica** holds a copy of that subset. The [managed layout](deploy/layout.json) has two groups with two replicas each. A query needs one response from each group at the same published journal position. Counting both copies would double the collection statistics and duplicate results.

Standalone mode uses one server per shard and omits the gateway journal and replication workers. Both modes expose the same [Protobuf contract](nexus/api.proto).

### Technology choices

| Component | How Nexus uses it | Why it fits |
| --- | --- | --- |
| Python and `ThreadPoolExecutor` | The coordinator sends partition RPCs concurrently. | Shards can work in parallel while the coordinator waits on network I/O. |
| gRPC and Protocol Buffers | Define typed client and partition services, generate Python bindings, and propagate deadlines. | One contract covers public requests and internal ranking plans. |
| SQLite in WAL mode | Store raw documents, journal events, and replica positions. | Transactions let a replica persist a batch and its progress together. Restarting requires rebuilding the in-memory index. |
| Inverted index and BM25 | Map each token to document IDs and occurrence counts, then score matching documents. | Lexical queries visit matching postings and skip query embedding. |
| Trie | Store the active vocabulary one character at a time. | Prefix lookup can skip unrelated branches and stop after enough completions. |
| NumPy, ONNX Runtime, and FAISS | Support a small offline model, MiniLM inference, and optional HNSW vector retrieval. | The base setup runs without model downloads. Larger collections can trade some neighbor recall for faster candidate selection. |
| Docker Compose, Prometheus, and Grafana | Start the services, collect RPC histograms and replica metrics, and visualize them. | A local deployment can reproduce failure scenarios and show their effects on latency and lag. |

## How we built the dataset

The public catalog combines **18 hand-written examples** and **2,030 Python standard-library API excerpts**. The examples make it easy to test familiar concepts such as cars, programming, and search. The API excerpts add real technical vocabulary, overlapping terms, and varied document lengths.

### From Python source to searchable documents

1. **Seed the collection.** [The dashboard seed list](dashboard/cluster.py) supplies IDs `doc-001` through `doc-018`. The bicycle repair example mentions a puncture, so a query for `flat tire` can demonstrate a match with different wording.
2. **Extract API documentation.** [The catalog builder](dashboard/catalog.py) locates the Python standard library with `sysconfig` and reads source files with `ast.parse`. It skips third-party packages, test directories, and private modules. It extracts docstrings from public classes, functions, and methods without importing the scanned modules.
3. **Clean and validate.** The builder collapses whitespace, skips descriptions shorter than 24 characters, and keeps up to 240 characters of description. A qualified name such as `threading.enumerate` becomes the document ID. Replacing dots with spaces makes the API name searchable. Each record goes through the engine's token validation and a UTF-8 encoding check.
4. **Select a repeatable sample.** The builder sorts the qualified IDs by their SHA-256 digests and takes the first 2,030. This avoids filling the collection with alphabetically early modules. The selection repeats for the same source tree. Python versions and installed standard-library files can change the candidate pool.
5. **Encode the documents.** The [MiniLM loader](nexus/vectors.py) checks the pinned tokenizer and ONNX model files against their expected digests. The builder writes `data/docs.json` and `data/vectors.npy` inside the image. Row order follows document order, giving a **2,048 × 384** embedding matrix.
6. **Export the browser edition.** The [exporter](deploy/static/export.py) assigns each ID to its managed group and records the replica positions. It encodes selected example queries and the 4,096 most frequent terms, removes duplicates, and compresses vectors to signed 8-bit values. The browser normalizes them after loading. Custom queries average known term vectors when no saved phrase matches.

A shortened record from the deployed catalog looks like this.

```json
{
  "id": "threading.enumerate",
  "text": "threading enumerate • Return a list of all Thread objects currently alive. …",
  "group": "east"
}
```

### Rebuild and inspect the catalog

With Docker running and the local environment installed, build the image and export its sample data. The image build downloads model assets. The export runs with external networking disabled.

```sh
make space-image
make space-export
.venv/bin/python - <<'PY'
import json
from collections import Counter
from pathlib import Path

data = json.loads(Path("data/space-export.json").read_text())
docs = data["catalog"]
print("Documents", len(docs))
print("Unique IDs", len({doc["id"] for doc in docs}))
print("Documents per shard", Counter(doc["group"] for doc in docs))
print("First API excerpt", docs[18])
PY
```

The catalog should contain 2,048 unique IDs. In the published export, rendezvous hashing assigned **963 documents to east** and **1,085 to west**. Each group has two copies, but the catalog counts each document once. The [deployment guide](docs/spaces.md) explains how to preview the static bundle. The [Python license](https://arinpaul56-nexus-search.static.hf.space/python-license.txt) accompanies the excerpts.

The default CLI uses a separate [12-line training corpus](corpus.txt) to learn associations between words. It starts with an empty document store on first launch. The performance experiments use [separate synthetic datasets](#benchmarks).

## How indexing works

Follow the quick-start write for `travel` through [the coordinator and shard](nexus/server.py) and [the index](nexus/index.py).

1. The coordinator validates the request. Standalone routing takes an eight-byte BLAKE2b digest of the UTF-8 ID, interprets it as an unsigned big-endian integer, and takes the remainder modulo the shard count. With two shards, `travel` goes to shard 0 and `python` goes to shard 1.
2. The shard case-folds the text, extracts word tokens, counts occurrences, and computes a document vector. It commits the original ID and text to SQLite before updating the in-memory structures under its lock.
3. The inverted index stores a mapping such as `car → {travel: 1}`. A forward index records which terms belong to each document. The shard also tracks document lengths, total tokens, vectors, and a trie of active terms.
4. Reusing an ID replaces the old document. The forward index lets Nexus remove obsolete postings without scanning the vocabulary. When a term loses its last posting, the trie removes it too.

Try replacing the example and checking both search and autocomplete.

```sh
.venv/bin/python -m nexus.client put travel "train rail station"
.venv/bin/python -m nexus.client find car
.venv/bin/python -m nexus.client suggest c
```

With only the two example documents, `car` now has no lexical hits and `compiler` is the only remaining completion for `c`.

## How distributed search works

### Two rounds produce comparable scores

```mermaid
sequenceDiagram
    participant C as Client
    participant G as Coordinator
    participant A as Shard 0
    participant B as Shard 1
    C->>G: Find(car, k=1)
    par Gather statistics
        G->>A: Describe(car)
        A-->>G: N=1, tokens=3, df=1
    and
        G->>B: Describe(car)
        B-->>G: N=1, tokens=3, df=0
    end
    G->>G: Combine N=2, tokens=6, df=1
    par Score with shared statistics
        G->>A: Rank(query, stats)
        A-->>G: travel, 0.6931
    and
        G->>B: Rank(query, stats)
        B-->>G: No matches
    end
    G-->>C: Top hit travel
```

The diagram uses the original two documents before replacement. A shard looking only at its own data would see `car` in every local document. Across the collection it occurs in half the documents. The first round gives both shards the same view of term rarity and average document length. The coordinator also checks that their model versions agree.

Each shard returns at most *k* results. A document outside its local top *k* already has *k* documents ahead of it, so it cannot enter the global top *k* under the same ordering. The coordinator merges by descending score, then ascending ID. Approximate vector retrieval can still omit a candidate before scoring.

The coordinator shares a three-second budget across downstream calls, subject to the client's deadline. In standalone mode, it checks a write counter between rounds and after ranking. If the counter changes, it retries up to three total attempts. A missing partition causes an error so clients can distinguish an incomplete search from an empty result.

### BM25 and hybrid scoring

[The ranker](nexus/index.py) visits each distinct query term once. For a term appearing `tf` times in a document of length `L`, it computes the following contribution.

```text
idf = ln(1 + (N - df + 0.5) / (df + 0.5))
term_score = idf × tf × (k1 + 1) / (tf + k1 × (1 - b + b × L / avgL))
```

`N` counts documents, `df` counts documents containing the term, and `avgL` is the mean document length. Nexus sums contributions with `k1 = 1.2` and `b = 0.75`. Repeated occurrences have diminishing returns, and length normalization accounts for longer documents having more chances to match.

For `car` in the quick start, `N = 2`, `df = 1`, `tf = 1`, and `L = avgL = 3`. The frequency factor equals 1, leaving `ln(2) ≈ 0.6931`.

At semantic weight zero, the engine returns raw BM25. For a positive weight `w`, it bounds the lexical component and clips negative cosine values.

```text
score = (1 - w) × BM25 / (1 + BM25) + w × max(0, cosine)
```

A document with no matching terms can still rank through cosine similarity. Compare result ordering across modes because their score scales differ.

### Semantic retrieval and autocomplete

- **Offline model.** [NumPy-based latent semantic analysis](nexus/model.py) builds a TF-IDF matrix and uses singular value decomposition to project words into three dimensions. Queries entirely outside the training vocabulary receive no semantic signal.
- **MiniLM.** [ONNX Runtime](nexus/vectors.py) encodes up to 256 tokens, averages the non-padding token representations, and normalizes the 384-dimensional vector. Each encoder caches up to 256 query vectors.
- **FAISS HNSW.** With approximate search enabled, each shard requests up to `max(64, 4 × k)` vector candidates, unions them with lexical matches, then rescores the set. Replacements leave stale graph rows. Nexus filters those rows and periodically rebuilds the graph. See the [ranking guide](docs/search-ranking.md).
- **Trie autocomplete.** Each shard walks the prefix, visits child branches in lexical order, and stops at *k* terms. The coordinator deduplicates and sorts the shard responses before applying the final limit.

## Replication, failover, and recovery

The [managed gateway](nexus/managed.py) uses rendezvous hashing to choose the group with the highest hash for each document ID. Group names determine placement, so adding another replica to an existing group preserves ownership.

| Event | Implementation and guarantee |
| --- | --- |
| A client writes a document | The gateway appends it to a SQLite journal. Workers read ordered batches of up to eight events. Each replica receives the documents its group owns and advances its journal position even for an empty batch. |
| A replica applies a batch | [Replica.Apply](nexus/replica.py) rejects gaps and mismatched streams. One transaction stores the documents and position. The replica blocks reads if rebuilding the in-memory state fails. |
| The gateway acknowledges a write | At least one matching-model replica in every group has reached the write position. A timeout can occur after the durable journal commit, so the write can still appear later. |
| A replica fails | The gateway can retry on a secondary that holds the pinned position. Each replica checks both stream and position. If any group loses every copy of that snapshot, the query fails. |
| The layout changes | New groups replay the journal while the active layout serves requests. The gateway switches after every candidate replica reaches the current position with the expected model. |

### What happens during a slow write?

Suppose both groups can serve position 41. The gateway journals a replacement at 42. East finishes first and keeps both versions. While west is catching up, new searches and completions still read 41 from both groups. When one compatible replica in each group reaches 42, the gateway publishes 42 and acknowledges the replacement. A search that started at 41 finishes there, even if publication happened between `Describe` and `Rank`.

Each replica maintains two in-memory index buffers. A slow reader can delay reuse of its older buffer and therefore the next write acknowledgment. The gateway continues admitting searches at the published position. See the [locking and recovery details](docs/replication.md) and [concurrency tests](tests/test_snapshots.py).

Standalone placement depends on the order and number of shard addresses. Changing either requires reindexing. See [managed migration](docs/replication.md) and [verified journal backups](docs/deployment.md#journal-backups) for operational procedures.

## API

| RPC | CLI | Behavior |
| --- | --- | --- |
| `Upsert(Document)` | `put ID TEXT` | Insert or replace the document with this ID |
| `Find(Query)` | `find TEXT -k 10 --weight 0` | Return ranked IDs and the final, BM25, and cosine scores |
| `Suggest(Query)` | `suggest PREFIX -k 10` | Return unique terms in lexical order |

The [client](nexus/client.py) defaults to `127.0.0.1:50051`. Place `--target` and `--tls-dir` before the command. Choose 1–100 results and a semantic weight from 0 to 1. IDs must be nonblank and at most 128 characters. Documents allow 65,536 characters and queries allow 512. Protobuf JSON omits default values, so an empty result can appear as `{}`.

## Interactive dashboard

After [local setup](#run-locally), run `make dashboard` and open [localhost:8791](http://127.0.0.1:8791/). The dashboard starts its own temporary cluster with the 18 seed documents. Stopping it clears that session's changes.

For MiniLM and FAISS, stop the default dashboard first, then run the following commands with curl available.

```sh
.venv/bin/python -m pip install -r requirements-vector.txt
.venv/bin/python -m nexus.vectors
OMP_NUM_THREADS=1 .venv/bin/python -m dashboard --vectors
```

In **Cluster**, stop `east-01` and run a workload. Observe the secondary read count, add a document, restart the replica, and watch its lag return to zero. The [dashboard guide](docs/dashboard.md) explains each measurement.

The managed Compose setup uses [mutual TLS](nexus/transport.py) to authenticate peers. The [gRPC interceptor](nexus/metrics.py) checks writer identities, enforces a process-wide request quota when configured, and records latency by method and status. [Prometheus alerts](deploy/alerts.yml) cover unavailable targets, gateway readiness, replication lag, and slow searches. The [Grafana dashboard](deploy/panels/nexus.json) visualizes these signals.

## Testing

```sh
make check
```

This regenerates Protobuf bindings, runs pytest, and checks lint and formatting with Ruff. Install the optional vector dependencies and assets above to include transformer and FAISS coverage.

| What to verify | Tests |
| --- | --- |
| BM25 arithmetic, semantic ranking, and completion | [BM25](tests/test_bm25.py) · [Semantic retrieval](tests/test_semantic.py) · [Trie](tests/test_trie.py) |
| Routing, shared statistics, and live RPC behavior | [Sharding](tests/test_sharding.py) · [gRPC](tests/test_grpc.py) |
| Concurrent writes, recovery, failover, and migration | [Recovery](tests/test_recovery.py) · [Managed cluster](tests/test_managed.py) |
| Authentication, metrics, and demo isolation | [TLS](tests/test_tls.py) · [Observability](tests/test_observability.py) · [Public demo](tests/test_public.py) |

[GitHub Actions](.github/workflows/check.yaml) also builds and exercises the containers, exports the static catalog, and checks the browser search implementation.

## Search quality

We labeled [24 queries](benchmarks/judgments.json) against the [18 example documents](dashboard/cluster.py). Each query has one or two relevant IDs. The set includes exact terms, paraphrases and mixed queries. All three modes rank the same collection using the [Python ranker](nexus/index.py) and exhaustive retrieval. This isolates ranking from approximate neighbor selection.

| Mode | Semantic weight | Recall@3 | nDCG@3 |
| --- | ---: | ---: | ---: |
| BM25 | 0 | 0.7708 | 0.7547 |
| MiniLM cosine | 1 | 1.0000 | 0.9967 |
| Hybrid | 0.6 | 0.9792 | 0.9224 |

Recall@3 is the fraction of labeled relevant documents present in the first three hits. With binary labels, nDCG@3 gives more credit for an earlier hit and divides by the ideal score. The table averages each metric across queries.

**MiniLM ranked best on this small set.** For `flat tire on my bike`, BM25 retrieved a car maintenance guide because it contains `tire`. MiniLM ranked the bicycle repair guide first. Hybrid placed it second, earning full recall but only 0.631 nDCG. These project-authored labels are a diagnostic sample. They cannot establish the best weight for the 2,048-document browser catalog or a new domain.

After [installing the vector dependencies and model](#interactive-dashboard), reproduce the [per-query results](benchmarks/quality.json) with the [evaluation script](benchmarks/quality.py).

```sh
.venv/bin/python -m benchmarks.quality
```

## Benchmarks

### Replicated mixed workload

The [load generator](nexus/load.py) creates a fresh gateway and four replicas. Each synthetic document has common words, a district shared by many documents, a city, and a unique item token.

```python
text = f"river district{i % 1000} city{i % 100} bridge item{i}"
```

With 100,000 documents, each district appears 100 times. The driver issues district searches, prefix completions, and replacements of existing IDs. The [original run before snapshot reads](benchmarks/replicated-load.json) used 24 clients and 20,000 requests on plaintext loopback connections. It reported zero errors, 4,523.9 initial inserts/s, and 1,828.8 successful mixed operations/s.

| Operation | Requests | p50 ms | p95 ms | p99 ms |
| --- | ---: | ---: | ---: | ---: |
| Lexical search | 17,000 | 11.49 | 22.35 | 43.24 |
| Autocomplete | 2,000 | 10.18 | 21.17 | 34.40 |
| Upsert | 1,000 | 10.65 | 19.62 | 41.21 |

The [snapshot-read run](benchmarks/snapshot-load.json) completed the same workload with zero reported errors, **2,066.7 operations/s**, **19.07 ms p95 search** and **35.64 ms p99 upsert**. Initial ingestion was slower at **2,591.3 documents/s**. Each replica now maintains two index buffers.

Both runs exclude cross-host network latency, TLS and transformer inference. The original report lacks hardware metadata, so the difference between these single runs cannot establish a speedup. See the [full snapshot results](docs/benchmarking.md#snapshot-reads).

### Shard count and vector recall

The [standalone driver](nexus/bench.py) cycles through three topic phrases and appends a topic bucket and unique item ID. The [repeat runner](benchmarks/repeat.py) alternates one and two shards across five rounds and reports median throughput and latency percentiles.

The [ANN evaluator](nexus/ann_eval.py) uses NumPy seed 42 to generate 10,000 normalized 384-dimensional vectors and 100 separate query vectors. It compares the top ten reranked neighbors from 64 candidates against exhaustive search. Increasing HNSW search effort from [96](benchmarks/ann-ef96.json) to [384](benchmarks/ann.json) raised mean recall@10 from **65.4% to 96.4%** and increased p95 lookup time from **0.369 ms to 2.267 ms**. This measures how closely approximate search reproduces exact neighbors. Human relevance requires judged queries.

```sh
.venv/bin/python -m nexus.load --docs 100000 --requests 20000 --clients 24
.venv/bin/python -m benchmarks.repeat --rounds 5 --docs 1000 --requests 600 --clients 4
.venv/bin/python -m nexus.ann_eval
```

See [benchmark methodology](docs/benchmarking.md) for the experimental conditions and raw reports.

## Operational limits

The managed gateway is a single point of failure. Every replica processes the journal stream, the journal retains historical document bodies, and both index buffers must fit in memory. The Compose environments target local evaluation. A multi-host deployment would need gateway recovery or failover, safe journal compaction, certificate rotation, and measured recovery times under host failure.

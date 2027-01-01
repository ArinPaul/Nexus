# Nexus

[**Try the live demo**](https://arinpaul56-nexus-search.static.hf.space/#search) · [Quick start](#run-locally) · [Architecture](#architecture) · [Dataset](#how-we-built-the-dataset) · [Search quality](#search-quality) · [Benchmarks](#benchmarks) · [Deployment](docs/deployment.md)

Nexus is a distributed search engine written in Python. It ranks documents by keyword relevance and semantic similarity, completes prefixes as you type, and serves queries across replicated shards through a gRPC API.

[![Nexus dashboard showing browser search latency, document distribution across two shards, and recorded replica health](docs/images/dashboard.png)](https://arinpaul56-nexus-search.static.hf.space/#overview)

*The [interactive dashboard](https://arinpaul56-nexus-search.static.hf.space/#overview) measures search latency in your browser. Replica health comes from a recorded Nexus cluster run.*

Two questions drive the design. **How do you compare scores from different shards?** Nexus collects global term statistics before ranking. **How do you keep serving reads when a replica falls behind?** The managed gateway pins each query to the latest position available across all shard groups. Readers can keep using that snapshot while a newer write replicates.

On [BEIR SciFact](#search-quality), the tuned hybrid reached **0.7114 nDCG@10** across 300 held-out queries, compared with **0.6617 for BM25** and **0.6451 for MiniLM**. The [load measurements](#benchmarks) separate selective lookups, common terms and live MiniLM inference.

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

The catalog should contain 2,048 unique IDs. In the published export, rendezvous hashing assigned **963 documents to east** and **1,085 to west**. Each group has two copies, but the catalog counts each document once. The [Python license](https://arinpaul56-nexus-search.static.hf.space/python-license.txt) accompanies the excerpts.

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

The coordinator merges shard results by descending score and breaks ties by ascending document ID. The [request flow guide](docs/architecture.md#read-path) explains why local top *k* is sufficient and how the coordinator handles concurrent writes.

### BM25 and hybrid scoring

BM25 rewards rare terms, discounts repeated occurrences and accounts for document length. In the quick start, `car` occurs once in one of two equal-length documents. Its term frequency factor is 1, so its score is `ln(2) ≈ 0.6931`.

At weight zero the engine skips embeddings. A positive weight blends a bounded lexical score with cosine similarity, so a document can rank without sharing a query term. The [ranking guide](docs/search-ranking.md) covers the formulas, model choices and FAISS candidate selection.

[Shard ranking](nexus/server.py) runs query encoding outside the index lock. After inference, the shard [rechecks the pinned snapshot](docs/replication.md#query-encoding-during-replay) before scoring.

### Semantic retrieval and autocomplete

The default model learns associations from the bundled corpus. MiniLM adds pretrained embeddings for broader coverage. Autocomplete uses the indexed vocabulary independently of the model. Each shard walks its trie in lexical order and returns up to *k* completions. The coordinator merges the lists and removes duplicates.

## Replication, failover, and recovery

The [managed gateway](nexus/managed.py) routes document IDs by rendezvous hashing and journals writes before replication. Acknowledgment requires one compatible replica in every group. A client timeout can leave a durable write pending. If a replica fails, the gateway can retry against another copy of the same snapshot.

### What happens during a slow write?

Suppose both groups can serve position 41. The gateway journals a replacement at 42. East finishes first and keeps both versions. While west is catching up, new searches and completions still read 41 from both groups. When one compatible replica in each group reaches 42, the gateway publishes 42 and acknowledges the replacement. A search that started at 41 finishes there, even if publication happened between `Describe` and `Rank`.

Each replica maintains two in-memory index buffers. A slow reader can delay reuse of its older buffer and therefore the next write acknowledgment. The gateway continues admitting searches at the published position. See the [locking and recovery details](docs/replication.md) and [concurrency tests](tests/test_snapshots.py).

See [layout migration](docs/replication.md#change-the-layout) and [verified journal backups](docs/deployment.md#journal-backups) for recovery procedures.

## API

| RPC | CLI | Behavior |
| --- | --- | --- |
| `Upsert(Document)` | `put ID TEXT` | Insert or replace the document with this ID |
| `Find(Query)` | `find TEXT -k 10 --weight 0` | Return ranked IDs and the final, BM25, and cosine scores |
| `Suggest(Query)` | `suggest PREFIX -k 10` | Return unique terms in lexical order |

The [client](nexus/client.py) defaults to `127.0.0.1:50051`. Place `--target` and `--tls-dir` before the command. Choose 1–100 results and a semantic weight from 0 to 1. IDs must be nonblank and at most 128 characters. Documents allow 65,536 characters and queries allow 512. Protobuf JSON omits default values, so an empty result can appear as `{}`.

## Interactive dashboard

After [local setup](#run-locally), run `make dashboard` and open [localhost:8791](http://127.0.0.1:8791/). The dashboard starts its own temporary cluster with the 18 seed documents. Stopping it clears that session's changes.

For MiniLM and FAISS, follow the [vector setup](docs/search-ranking.md#minilm-and-faiss). The [dashboard guide](docs/dashboard.md) covers launch options, session isolation and measurement boundaries.

The managed Compose setup uses [mutual TLS](nexus/transport.py) to authenticate peers. The [gRPC interceptor](nexus/metrics.py) checks writer identities, enforces a process-wide request quota when configured, and records latency by method and status. [Prometheus alerts](deploy/alerts.yml) cover unavailable targets, gateway readiness, replication lag, and slow searches. The [Grafana dashboard](deploy/panels/nexus.json) visualizes these signals.

## Testing

```sh
make check
```

This regenerates Protobuf bindings, runs pytest, and checks lint and formatting with Ruff. Install the [optional vector dependencies and assets](docs/search-ranking.md#minilm-and-faiss) to include transformer and FAISS coverage.

| What to verify | Tests |
| --- | --- |
| BM25 arithmetic, semantic ranking, and completion | [BM25](tests/test_bm25.py) · [Semantic retrieval](tests/test_semantic.py) · [Trie](tests/test_trie.py) |
| Routing, shared statistics, and live RPC behavior | [Sharding](tests/test_sharding.py) · [gRPC](tests/test_grpc.py) |
| Concurrent writes, recovery, failover, and migration | [Recovery](tests/test_recovery.py) · [Managed cluster](tests/test_managed.py) |
| Authentication, metrics, and demo isolation | [TLS](tests/test_tls.py) · [Observability](tests/test_observability.py) · [Public demo](tests/test_public.py) |

[GitHub Actions](.github/workflows/check.yaml) also builds and exercises the containers, exports the static catalog, and checks the browser search implementation.

## Search quality

### BEIR SciFact

The [public SciFact collection](https://github.com/beir-cellar/beir/wiki/Datasets-available) contains 5,183 documents. We selected fusion parameters by nDCG@10 on 807 training queries after excluding two normalized text overlaps with the test set. The table reports all 300 held-out test queries. Higher scores are better.

| Ranker | Recall@10 | nDCG@10 |
| --- | ---: | ---: |
| BM25 | 0.7909 | 0.6617 |
| MiniLM | 0.7833 | 0.6451 |
| Linear hybrid, weight 0.6 | 0.8256 | 0.6792 |
| Linear hybrid, tuned weight 0.2 | 0.8382 | 0.7114 |
| Reciprocal rank fusion, equal weights, constant 1 | 0.8460 | 0.7060 |

The tuned linear blend ranked relevant documents earliest on average. Reciprocal rank fusion recovered the largest fraction of relevant documents in the first ten hits. It combines ranks from two top-100 lists and is an offline experiment. The gRPC API already supports the tuned linear setting through `semantic_weight=0.2`. The browser demo keeps its existing weight.

[Reproduce the experiment](docs/benchmarking.md#scifact-retrieval) · [Training grid and test results](benchmarks/scifact.json) · [Evaluator](benchmarks/scifact.py)

### Small diagnostic set

We labeled [24 queries](benchmarks/judgments.json) against the [18 example documents](dashboard/cluster.py). Each query has one or two relevant IDs. The set includes exact terms, paraphrases and mixed queries. All three modes rank the same collection using the [Python ranker](nexus/index.py) and exhaustive retrieval. This isolates ranking from approximate neighbor selection.

| Mode | Semantic weight | Recall@3 | nDCG@3 |
| --- | ---: | ---: | ---: |
| BM25 | 0 | 0.7708 | 0.7547 |
| MiniLM cosine | 1 | 1.0000 | 0.9967 |
| Hybrid | 0.6 | 0.9792 | 0.9224 |

Recall@3 is the fraction of labeled relevant documents present in the first three hits. With binary labels, nDCG@3 gives more credit for an earlier hit and divides by the ideal score. The table averages each metric across queries.

**MiniLM ranked best on this small set.** For `flat tire on my bike`, BM25 retrieved a car maintenance guide because it contains `tire`. MiniLM ranked the bicycle repair guide first. Hybrid placed it second, earning full recall but only 0.631 nDCG. These project-authored labels are a diagnostic sample. They cannot establish the best weight for the 2,048-document browser catalog or a new domain.

After [installing the vector dependencies and model](docs/search-ranking.md#minilm-and-faiss), reproduce the [per-query results](benchmarks/quality.json) with the [evaluation script](benchmarks/quality.py).

```sh
.venv/bin/python -m benchmarks.quality
```

## Benchmarks

### Search latency by workload

One gateway and four replicas served 24 clients over plaintext loopback on an Apple M4. Each request retrieved ten results. The synthetic phases used 100,000 documents. The SciFact phases used 5,183 documents and live MiniLM query inference for both hybrid weights.

| Find workload | Requests | Searches/s | p95 ms | p99 ms |
| --- | ---: | ---: | ---: | ---: |
| District, 0.1% match | 1,000 | 2,073.7 | 16.52 | 18.99 |
| City, 1% match | 1,000 | 1,807.6 | 19.60 | 23.42 |
| River, 100% match | 1,000 | 63.8 | 423.60 | 454.52 |
| SciFact BM25 | 300 | 619.1 | 45.27 | 48.43 |
| SciFact hybrid, weight 0.6 | 300 | 265.8 | 108.01 | 114.64 |
| SciFact hybrid, weight 0.2 | 300 | 265.6 | 109.71 | 113.84 |

All 3,900 searches succeeded. The shared term forces BM25 to score every document. Moving query encoding outside the shard lock still leaves posting traversal and scoring serialized on each replica. On SciFact, the tuned hybrid improved nDCG@10 over BM25 by 0.0497 at about 2.4× the p95 latency. These single runs exclude cross-host latency and TLS.

[Reproduce the load profiles](docs/benchmarking.md#read-only-load-profiles) · [Raw timings](benchmarks/profiles.json)

### Replicated mixed workload

A gateway and four replicas served 20,000 requests from 24 clients over plaintext loopback against 100,000 synthetic documents. Find targeted a single district matching 0.1% of documents. Both historical runs reported zero errors. Latencies are in milliseconds.

| Run | Mixed ops/s | Initial docs/s | Search p95 | Upsert p99 |
| --- | ---: | ---: | ---: | ---: |
| [Snapshot reads](benchmarks/snapshot-load.json) | 2,066.7 | 2,591.3 | 19.07 | 35.64 |
| [Original](benchmarks/replicated-load.json) | 1,828.8 | 4,523.9 | 22.35 | 41.21 |

Initial ingestion was slower in the snapshot run. The original report lacks hardware metadata, so these single runs cannot establish a speedup. See [workload generation, reproduction commands and latency percentiles](docs/benchmarking.md).

### Vector recall

Increasing HNSW search effort raised recall@10 from **65.4% to 96.4%** while p95 lookup latency rose from **0.369 ms to 2.267 ms**. The [ANN experiment](docs/benchmarking.md#vector-candidate-recall) measures agreement with exact neighbors. The [labeled query evaluation](#search-quality) measures relevance.

## Operational limits

The managed gateway is a single point of failure. Every replica processes the journal stream, the journal retains historical document bodies, and both index buffers must fit in memory. The Compose environments target local evaluation. A multi-host deployment would need gateway recovery or failover, safe journal compaction, certificate rotation, and measured recovery times under host failure.

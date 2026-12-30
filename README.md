# Nexus

[**Live demo**](https://arinpaul56-nexus-search.static.hf.space/#search) · [Architecture](docs/architecture.md) · [Benchmarks](docs/benchmarking.md)

Nexus is a distributed search engine written in Python. It combines BM25 over an inverted index, vector similarity, and trie autocomplete behind a gRPC API. Shards share collection statistics so a term gets the same rarity weight everywhere.

In a [recorded local run](benchmarks/replicated-load.json) with 100,000 synthetic documents and 24 clients, Nexus handled **1,829 mixed operations/s** with **22.35 ms p95 lexical search latency**. The run used plaintext loopback connections. See [benchmark conditions](docs/benchmarking.md) before comparing systems.

## Architecture

```mermaid
flowchart LR
    C[Client] -->|gRPC| G[Coordinator]
    G -->|Describe and Rank| A[Shard A]
    G -->|Describe and Rank| B[Shard B]
    A --> DA[(SQLite A)]
    B --> DB[(SQLite B)]
```

**Standalone** runs the coordinator and two shards. Each shard rebuilds its in-memory indexes from SQLite on startup. **Managed** adds a journaled gateway, replicated shard groups, online migration, mutual TLS, and monitoring. Both expose the same [Search service](nexus/api.proto).

## Public demo build

The [free Static Space](docs/spaces.md) runs BM25, trie autocomplete, and hybrid search over 2,048 documents in your browser. It uses precomputed MiniLM vectors and displays browser timings alongside a recorded gRPC cluster snapshot and failover exercise. Try `automobile` at weights 0 and 0.6. Use the local dashboard below for live replica operations and FAISS.

## Interactive dashboard

After installing the [local dependencies](#run-locally), run `make dashboard` and open [Nexus on localhost](http://127.0.0.1:8791/). This command starts its own temporary cluster. It needs no Docker services or separate launcher.

- Try `automobile` with semantic weights 0 and 0.6, inspect BM25 and cosine scores, and type `se` for prefix suggestions.
- Add a document, check its shard assignment, and run a workload to refresh the latency chart.
- Stop a replica, observe secondary reads, restart it, and migrate the collection to three shards.

See the [dashboard guide](docs/dashboard.md) for MiniLM mode, metric definitions, and data lifetime.

## Run locally

Use Python 3.13, Make, and OpenSSL with `req -addext` support on Linux or macOS. Run commands from the repository root. In the first terminal, install dependencies, generate the Protobuf bindings, and start the standalone cluster.

```sh
python3.13 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
make proto
.venv/bin/python -m nexus.local
```

In another terminal, index two documents and compare lexical and hybrid search.

```sh
.venv/bin/python -m nexus.client put a "car road driver"
.venv/bin/python -m nexus.client put b "python language compiler"
.venv/bin/python -m nexus.client find car
.venv/bin/python -m nexus.client find automobile
.venv/bin/python -m nexus.client find automobile --weight 0.6 -k 1
.venv/bin/python -m nexus.client suggest c
```

On an empty cluster, `car` matches document `a`. The lexical query for `automobile` returns no hits. Hybrid search retrieves `a` using the bundled semantic model. The prefix `c` returns `car` and `compiler`.

Stop the first terminal with Ctrl+C. Documents persist in `data/0.db` and `data/1.db`. Keep ports 50051–50053 free for the cluster.

## API

| RPC | CLI | Behavior |
| --- | --- | --- |
| `Upsert(Document)` | `put ID TEXT` | Insert or replace the document with this ID |
| `Find(Query)` | `find TEXT -k 10 --weight 0` | Return ranked IDs, scores, and component scores |
| `Suggest(Query)` | `suggest PREFIX -k 10` | Return unique terms in lexical order |

The CLI defaults to `127.0.0.1:50051`. Place `--target` and `--tls-dir` before the command. Choose a result count from 1 to 100 and a semantic weight from 0 to 1. Protobuf JSON omits default values, so an empty result can appear as `{}`.

## Test and benchmark

```sh
make check
.venv/bin/python -m benchmarks.repeat
```

`make check` regenerates bindings, runs pytest, and checks lint and formatting with Ruff. Tests cover scoring, live gRPC requests, concurrent writes, recovery, TLS permissions, replica failover, and migration. For MiniLM and FAISS coverage, install the [optional vector dependencies](docs/search-ranking.md#minilm-and-faiss) first.

## Engineering guides

- [Architecture](docs/architecture.md) covers routing, query execution, and persistence.
- [Search ranking](docs/search-ranking.md) describes BM25, hybrid scoring, and approximate retrieval.
- [Replication](docs/replication.md) explains acknowledgment, stale replicas, and online migration.
- [Benchmarking](docs/benchmarking.md) gives commands and raw results for three workloads.
- [Deployment](docs/deployment.md) covers Docker Compose, monitoring, and backups.

## Operational limits

The managed gateway is a single point of failure. Its journal grows with every write, and each shard's active index must fit in memory. Priorities for a multi-host deployment include gateway failover, safe journal compaction, and measured recovery times under host failure. The included Compose environments target local evaluation.

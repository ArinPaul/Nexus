# Nexus

A Python 3.13 distributed search engine with global BM25 ranking, trie autocomplete and optional MiniLM and FAISS retrieval. The [annotated source tutorial](WALKTHROUGH.md) covers the first implementation. Each lesson below includes code and tests.

| Lesson | What you can reproduce |
|---|---|
| [1 · Inverted indexing](LESSON_01.md) | Trace tokens, postings and replacements |
| [2 · BM25](LESSON_02.md) | Calculate a ranking by hand |
| [3 · Trie autocomplete](LESSON_03.md) | Watch branches appear and disappear |
| [4 · Protobuf and gRPC](LESSON_04.md) | Decode a real autocomplete request |
| [5 · Sharding](LESSON_05.md) | Compare local and global scores and simulate an outage |
| [6 · Semantic retrieval](LESSON_06.md) | Inspect vectors, hybrid scoring, recall and nDCG |
| [7 · Persistence and concurrency](LESSON_07.md) | Run concurrent writes and recover a snapshot |
| [8 · Benchmarking](LESSON_08.md) | Compare five-run medians before and after optimization |
| [9 · Production hardening](LESSON_09.md) | Test mutual TLS and simulate a shard membership change |
| [10 · Transformer retrieval](LESSON_10.md) | Verify MiniLM weights, encode text locally and benchmark HNSW recall |
| [11 · Replication](LESSON_11.md) | Stop a shard, continue serving and replay missed writes |
| [12 · Online migration](LESSON_12.md) | Change the number of logical groups, check cutover and export a verified journal snapshot |
| [13 · Deployment and monitoring](LESSON_13.md) | Start mutual TLS, test roles and inspect Prometheus and Grafana |
| [14 · Mixed load](LESSON_14.md) | Exercise a replicated cluster with 100,000 synthetic documents |

## Choose a configuration

The original local launcher and compose.yaml use two standalone shards and plaintext loopback access. The opt-in managed project below uses separate storage, two logical groups of two replicas, a durable gateway journal and development mutual TLS. Keep these layouts separate. An existing standalone database needs an explicit export and reindex before switching.

### Quick start for managed mode

From the project root after Python setup in section 2, run the following with Docker Desktop running. The build and first model download require network access. The optional host libraries enable the local vector labs. The CPU model is mounted read-only in the container.

```sh
.venv/bin/python -m pip install -r requirements-vector.txt
.venv/bin/python -m nexus.vectors
docker build --build-arg VECTORS=1 -t nexus-search:managed .
docker compose -f compose.managed.yaml --profile monitoring up -d --wait --wait-timeout 120
docker compose -f compose.managed.yaml run --rm --no-deps writer put travel "bicycle puncture repair"
docker compose -f compose.managed.yaml run --rm --no-deps reader find "flat tire" --weight 0.6
```

Open [Grafana](http://127.0.0.1:13000/d/nexus) or [Prometheus](http://127.0.0.1:19090/targets) after startup. These loopback monitoring services are for a trusted local machine. Shut down while preserving the managed volumes with `docker compose -f compose.managed.yaml --profile monitoring down`.

### Reproduce the evidence

```sh
.venv/bin/python -m nexus.lesson_vectors
.venv/bin/python -m nexus.ann_eval
.venv/bin/python -m nexus.lesson_cluster
.venv/bin/python -m nexus.load --docs 100000 --requests 20000 --clients 24
make check
```

[Raw replicated load results](benchmarks/replicated-load.json) show 1,828.8 successful operations per second and 22.35 ms p95 for 17,000 Find calls in a 20,000-operation local lexical workload. The test uses four replica processes and one gateway without TLS. [ANN measurements](benchmarks/ann.json) are an independent synthetic vector retrieval test. See the lessons for scope and trade-offs.

## 1. Trace a standalone request

```text
Python CLI ──gRPC──▶ coordinator :50051
                       ├──gRPC──▶ shard 0 :50052 ──▶ SQLite 0
                       └──gRPC──▶ shard 1 :50053 ──▶ SQLite 1
```

* **Write**  Hash the UTF-8 document ID, select one shard, commit to disk and update postings, word prefixes and a normalized vector. Reusing an ID replaces the document.
* **Find**  Ask both shards for corpus size, token counts and query document frequencies. Sum them and send the same statistics back to each shard. Merge their top k by descending score and ascending ID. A document below position k locally already has k better documents globally. This is why each shard can discard the rest.
* **Suggest**  Walk the prefix in each trie. Return the first k unique words in lexicographic order.
* **Failure**  A failed shard makes the search fail. The coordinator tries up to three times when a write overlaps ranking. This is best effort with a single coordinator. A timed-out write may still commit. Retry the same ID with the same content.

## 2. Set up locally

For a fresh checkout, use Python 3.13, Make and OpenSSL with req -addext support for the mutual TLS tests. On this Mac the system python3 is older, so use the explicit interpreter.

```sh
cd /Users/arinpaul/Desktop/Workspace/Nexus
/opt/anaconda3/bin/python -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
make proto
make check
```

On another machine where python3 is 3.13, run `make setup && make check`. The virtual environment isolates packages. The compiler turns the shared protobuf schema into Python messages and RPC plumbing. Run `make proto` after editing that schema.

## 3. Run the three processes

In terminal A, from this directory, run the launcher. Wait for all three listening messages.

```sh
.venv/bin/python -m nexus.local
```

In terminal B, from the same directory, run each command separately.

```sh
.venv/bin/python -m nexus.client put a "car road driver"
.venv/bin/python -m nexus.client put b "python language compiler"
.venv/bin/python -m nexus.client find car
.venv/bin/python -m nexus.client find automobile
.venv/bin/python -m nexus.client find automobile --weight 0.6 -k 1
.venv/bin/python -m nexus.client suggest c
```

With fresh data expect a, then an empty JSON object, then a again, then car and compiler. Protobuf JSON omits empty lists and zero fields. Ctrl+C in A stops the cluster. Relaunch and repeat the first search to verify recovery. Local databases stay under data/.

## 4. Test and benchmark

```sh
make check
.venv/bin/python -m nexus.bench --shards 1
.venv/bin/python -m nexus.bench --shards 2
```

The table below preserves the initial baseline. For the updated five-run results and raw JSON, see [Lesson 8](LESSON_08.md).

One measured run on Apple silicon, macOS, Python 3.13.9. Each configuration ingested 1,000 synthetic five-token documents sequentially, then ran 30 warmups and 600 timed RPCs per mode with four concurrent clients, six rotating queries and k = 10. Client latency includes local RPC time. A failed call stops the run.

| Shards | Mode | Queries/s | p50 ms | p95 ms | p99 ms |
|---:|---|---:|---:|---:|---:|
| 1 | BM25 | 2729.0 | 1.44 | 1.87 | 2.21 |
| 2 | BM25 | 2235.1 | 1.75 | 2.26 | 2.51 |
| 1 | Hybrid 0.6 | 1178.7 | 3.36 | 4.22 | 4.39 |
| 2 | Hybrid 0.6 | 1620.5 | 2.38 | 3.14 | 3.50 |

Writes per second were 3302.3 and 2951.9 respectively. Extra RPCs may outweigh parallelism on small postings. Hybrid scans every vector, giving the second process more computation to share. Test this explanation by varying --docs, --clients and --requests, alternating run order and reporting medians across at least five runs. These figures measure a small local workload only. There are no relevance judgments in this benchmark.

## 5. Deploy the standalone development cluster

Compose uses plaintext by default. See [Lesson 13](LESSON_13.md) for a separate TLS-enabled stack. Stop the native launcher first so port 50051 is free. Docker uses separate named volumes. Only the coordinator is published on host loopback.

```sh
docker compose config --quiet
docker build -t nexus-search:local .
docker compose up -d --no-build --wait --wait-timeout 90
docker compose ps
.venv/bin/python -m nexus.client find probe
docker compose logs --tail 30
docker compose down
```

Repeat step 3's client commands before shutdown for a live demo. Down preserves the volumes. Keep the order and number of shards fixed. Changing either requires exporting documents and reindexing into fresh volumes. Back up each SQLite database with SQLite's backup API and test restoring before changing the topology.

## 6. Review and publish updates

This checkout tracks origin/main. Check the destination and commits before publishing.

```sh
git status -sb
git remote -v
git log --oneline origin/main..HEAD
make check
git push origin main
gh run list
```

## 7. Present the evidence

A defensible résumé bullet is “Built a Python/gRPC search engine with two SQLite-backed shards, global BM25 scoring, trie autocomplete and latent semantic retrieval. Measured a median p95 of 2.94 ms over five runs of 600 hybrid queries on 1,000 synthetic documents with four local clients.”

For an interview, demonstrate replacing an ID and explain how stale words disappear. Show the parity test, then explain why adding a shard slowed the lexical workload.

### Boundaries before public production

* Managed mode has one gateway and one authoritative SQLite journal. Replicas automatically handle a missing shard member. Gateway or journal loss requires manual recovery. Add a consensus-backed control plane and replicated journal before promising high availability across hosts.
* The gateway acknowledges a durable local event and at least one current copy in each group. A timed-out write can still apply. Every replica scans the journal, which retains historical document bodies. Monitor disk growth, protect backups, plan retention and implement safe log compaction. Vectors and postings must fit in RAM.
* The supplied Compose deployment uses temporary development credentials and local-only monitoring. Provision independently managed identities, renew certificates, configure notification routing, set per-tenant limits and run recovery and overload drills before external exposure.
* Transformer input is truncated to 256 tokens. Measure search quality with domain-specific relevance judgments and tune recall versus latency on a representative dataset. The small hand-written query set and single-host synthetic results do not establish production capacity.

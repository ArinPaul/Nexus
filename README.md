# Nexus

A Python 3.13 distributed search engine you can run on one machine. The [annotated source tutorial](WALKTHROUGH.md) covers the first implementation. Each lesson below includes code and tests.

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

## 1. Trace a request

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

## 5. Deploy on a private development machine

Compose uses plaintext by default. See [Lesson 9](LESSON_09.md) for the opt-in mutual TLS flags. Stop the native launcher first so port 50051 is free. Docker uses separate named volumes. Only the coordinator is published on host loopback.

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

### Remaining work before public production

1. Enable mutual TLS with managed identities on both hops. Add per-method authorization, request quotas, certificate rotation and adversarial input tests.
2. Add replication, leader failover, durable routing metadata, online migration and recovery drills. Currently each shard and the coordinator are single points of failure. All indexes must fit in memory. Each shard serializes reads and writes.
3. Instrument per-shard latency, timeouts, retry counts, memory and queue depth. Load-test simultaneous reads and writes and verify consistency under interrupted RPCs.
4. Evaluate held-out queries with labeled relevance using recall@10 and nDCG@10. The 12-line corpus teaches only three broad topics. Unknown terms contribute zero semantic evidence. Replace dense SVD and exhaustive scanning for larger collections after measuring retrieval quality and cost.

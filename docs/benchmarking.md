# Benchmarking

Run these commands from the repository root after [local setup](../README.md#run-locally). The RPC harnesses launch their own processes. Keep the host otherwise idle and record the commit, hardware, Python version, and runtime settings for each comparison.

## Replicated mixed workload

```sh
.venv/bin/python -m nexus.load --docs 100000 --requests 20000 --clients 24
```

The generator assigns each document a district, city and unique item token.

```python
text = f"river district{i % 1000} city{i % 100} bridge item{i}"
```

At 100,000 documents each district occurs 100 times. Find searches a district, Suggest completes a prefix and Upsert replaces an existing ID.

The [load driver](../nexus/load.py) uses a gateway and four replicas on one machine. It exercises plaintext loopback RPCs with synthetic documents and lexical queries. The [recorded run](../benchmarks/replicated-load.json) ingested 4,523.9 documents/s before the mixed workload. It then completed 1,828.8 successful operations/s with zero reported errors.

| Operation | Requests | p50 ms | p95 ms | p99 ms |
| --- | ---: | ---: | ---: | ---: |
| Find | 17,000 | 11.49 | 22.35 | 43.24 |
| Suggest | 2,000 | 10.18 | 21.17 | 34.40 |
| Upsert | 1,000 | 10.65 | 19.62 | 41.21 |

Network distance, TLS, transformer inference, and multi-host failures require separate measurements. The JSON captures a single run and does not include hardware metadata.

### Snapshot reads

The [snapshot run](../benchmarks/snapshot-load.json) used the same command on an Apple M4 running macOS arm64 and CPython 3.13.9. Initial ingestion reached 2,591.3 documents/s. The mixed phase completed 20,000 requests in 9.677 seconds at 2,066.7 successful operations/s with zero reported errors.

| Operation | Requests | p50 ms | p95 ms | p99 ms |
| --- | ---: | ---: | ---: | ---: |
| Find | 17,000 | 11.45 | 19.07 | 25.81 |
| Suggest | 2,000 | 5.78 | 11.97 | 15.16 |
| Upsert | 1,000 | 10.98 | 22.46 | 35.64 |

Initial ingestion was slower in this run. Maintaining two index buffers adds work per update. To isolate its cost, repeat both revisions on the same host and measure memory alongside throughput. The [snapshot tests](../tests/test_snapshots.py) separately exercise delayed replication and queued writes.

## Standalone shard comparison

```sh
.venv/bin/python -m benchmarks.repeat --rounds 5 --docs 1000 --requests 600 --clients 4
```

The [standalone driver](../nexus/bench.py) cycles through three topic phrases with a topic bucket and unique item ID. The [runner](../benchmarks/repeat.py) alternates one and two shards to reduce ordering bias. It reports medians across rounds for both lexical and hybrid queries. A median of per-run p95 values differs from the p95 of pooled requests.

The historical [baseline](../benchmarks/before.json) and [subsequent run](../benchmarks/after.json) are separate measurements. To compare revisions, run the same workload on each revision with the same environment.

## Vector candidate recall

Install the [vector dependencies](search-ranking.md#minilm-and-faiss), then run the current HNSW configuration.

```sh
.venv/bin/python -m nexus.ann_eval
```

The [evaluator](../nexus/ann_eval.py) compares approximate retrieval against exact neighbors on 10,000 normalized 384-dimensional vectors generated with NumPy seed 42. It uses 100 separate probes and reranks 64 candidates per probe.

| Search effort | Mean recall@10 | p95 lookup ms |
| --- | ---: | ---: |
| [efSearch 96](../benchmarks/ann-ef96.json) | 0.654 | 0.369 |
| [efSearch 384](../benchmarks/ann.json) | 0.964 | 2.267 |

The larger search budget recovered more exact neighbors at higher latency. This measures index approximation. For the separate relevance evaluation, see [labeled queries and reproduction steps](../README.md#search-quality).

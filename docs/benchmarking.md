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

## SciFact retrieval

The [BEIR dataset catalog](https://github.com/beir-cellar/beir/wiki/Datasets-available) links to the SciFact archive. Install [MiniLM](search-ranking.md#minilm-and-faiss), then run from the repository root.

```sh
mkdir -p data
curl -fL https://public.ukp.informatik.tu-darmstadt.de/thakur/BEIR/datasets/scifact.zip -o data/scifact.zip
.venv/bin/python -m benchmarks.scifact > data/scifact-results.json
```

The [evaluator](../benchmarks/scifact.py) verifies the archive's SHA-256 against the recorded download. It joins each title and abstract with a space. BM25 sees all tokens. The pinned MiniLM encoder truncates at 256 model tokens. Local vector caches are keyed by model version and ordered input text. Only [aggregate results](../benchmarks/scifact.json) are committed.

Each query runs against the complete 5,183-document index without ANN pruning. The evaluator uses the service's scoring code with precomputed query vectors. It computes binary Recall@10 and nDCG@10 per query, then averages over query IDs. A positive judgment marks a relevant document. Unjudged hits receive zero credit.

### Selection protocol

1. Keep all 300 official test queries. Exclude two of the 809 train queries whose case-folded token sequences also occur in test. This removes exact normalized overlaps. Paraphrases and shared documents may still exist across splits.
2. On the remaining 807 train queries, evaluate linear semantic weights 0.2, 0.4, 0.6 and 0.8. For weighted reciprocal rank fusion (RRF), combine the top 100 from BM25 and MiniLM using constants 1, 10, 30 and 60 with semantic weights 0.25, 0.5 and 0.75.
3. Select each family's highest mean training nDCG@10, taking the first grid point on ties. Freeze both choices before scoring the test split. Also report standalone BM25, MiniLM and the original 0.6 blend.

RRF sums `(1-w)/(c + lexical_rank)` and `w/(c + semantic_rank)` using ranks starting at one. A document missing from either list contributes zero for that list. Equal scores sort by ascending document ID. Linear fusion scores the entire collection, so candidate depth is part of the comparison.

This is supervised parameter selection on SciFact. The model weights stay fixed. Results describe one dataset and do not establish statistical significance or transfer to the browser catalog.

## Read-only load profiles

After downloading SciFact and installing the vector model as above, run the [profile driver](../benchmarks/profiles.py).

```sh
.venv/bin/python -m benchmarks.profiles > data/profiles.json
```

The [recorded run](../benchmarks/profiles.json) used an Apple M4, macOS arm64 and CPython 3.13.9. Each disposable cluster used one gateway, two groups of two replicas and plaintext gRPC on loopback. After ingestion, 24 closed-loop clients issued Find requests with k = 10. The client measures elapsed RPC time, excluding time waiting in its executor queue. Percentiles include successful responses only. The driver counts empty responses and RPC errors separately and exits nonzero on query failures.

- **Term frequency across documents.** The first cluster uses the 100,000 synthetic documents described above. Each phase issues 1,000 lexical searches. The driver cycles through 1,000 district tokens, then 100 city tokens, then repeats the shared word `river`. All documents have equal length and each matched token occurs once. Both posting length and query repetition vary.
- **Live inference.** A fresh cluster indexes 5,183 SciFact titles and abstracts with MiniLM. Each phase replays the same 300 distinct test queries once in file order. The phases use BM25, then linear fusion at 0.6, then 0.2. Each participating replica has its own 256-entry query cache. The driver leaves caches intact between phases. Both hybrid configurations score all vectors without FAISS or the evaluator's precomputed query embeddings.

These are single fixed-order runs. The mixed workload includes writes and completions, while these profiles only measure searches. A comparison across corpora also changes text length, vocabulary and collection size. Use the within-corpus comparisons for interpreting latency. Setup uses bounded batches and retries an identical document at most twice after deadline expiry. The measurement client never retries a search.

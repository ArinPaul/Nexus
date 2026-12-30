# Lesson 8 · Measure and optimize ranking

A request for ten hits can score hundreds of documents. How many Protobuf Hit objects should the ranker construct? Here we measure the effect of deferring that work until the winners are known.

## 1. Run a quick check or a full experiment

```sh
.venv/bin/python -m nexus.lesson_benchmark --rounds 1 --docs 100 --requests 60 --clients 2
.venv/bin/python -m nexus.lesson_benchmark
.venv/bin/python -m pytest -q tests/test_lesson_benchmark.py
```

Each run prints JSON to stdout. To save a separate measurement, append `> /tmp/nexus-new-run.json` to the command. The default repeats five rounds, alternating which shard count runs first. Each configuration starts a clean local cluster. The raw [baseline](benchmarks/before.json) and [updated results](benchmarks/after.json) include all runs. The baseline used the ranker from commit ae54026. The benchmark driver is identical for both sets.

## 2. Read the measurements

Apple silicon, macOS, Python 3.13.9, loopback gRPC, 1,000 synthetic five-token documents, four closed-loop clients, six rotating queries, k = 10. Each mode executes 30 warmups followed by 600 timed requests in each run. That gives 24,000 measured searches across both builds, excluding warmups. Each cell is the median of five per-run values. The percentile columns summarize per-run percentiles rather than pooling samples.

| Shards | Mode | QPS before → after | p50 ms | p95 ms | p99 ms | QPS change |
|---:|---|---:|---:|---:|---:|---:|
| 1 | BM25 | 2733.1 → 3430.7 | 1.44 → 1.14 | 1.84 → 1.49 | 2.08 → 1.67 | +25.5% |
| 1 | Hybrid | 1156.6 → 1363.1 | 3.43 → 2.91 | 4.27 → 3.64 | 4.47 → 4.26 | +17.9% |
| 2 | BM25 | 2245.0 → 2327.1 | 1.75 → 1.69 | 2.23 → 2.13 | 2.46 → 2.42 | +3.7% |
| 2 | Hybrid | 1592.0 → 1735.6 | 2.47 → 2.22 | 3.14 → 2.94 | 3.53 → 3.35 | +9.0% |

QPS divides completed queries by elapsed wall time. p95 is the latency below which roughly 95 percent of requests finish. Less waiting and higher throughput are desirable. Hybrid still visits all vectors. For BM25 on these small documents, two shards cost more coordination time than the additional process saves. This experiment bundles two changes and runs the baseline first. It cannot separate their effects or control background system load. Test on representative production data before drawing capacity conclusions.

## 3. Inspect the optimized method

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

        weight = q.semantic_weight
        vector = self.model.encode(terms) if weight else None
        # A semantic match may have no lexical overlap.
        candidates = self.vectors if weight else scores

        def ranked_keys():
            for key in candidates:
                lexical = scores.get(key, 0.0)
                cosine = float(vector @ self.vectors[key]) if weight else 0.0
                score = lexical
                if weight:
                    score = (1 - weight) * lexical / (1 + lexical) + weight * max(
                        0, cosine
                    )
                if score > 1e-10:
                    yield -score, key, lexical, cosine

        # Unique IDs break ties. Build protobuf messages only for winners.
        return [
            pb.Hit(id=key, score=-negative, bm25=lexical, cosine=cosine)
            for negative, key, lexical, cosine in heapq.nsmallest(q.k, ranked_keys())
        ]
```

Previously, the query vector was computed for every search, and every positive score constructed a Protobuf Hit before the heap selected k. A lexical query now skips encoding. A candidate yields a tuple whose first two elements are negative score and ID. Python compares tuple elements in order, so a higher score comes first and IDs resolve ties. IDs are unique, making the remaining values payload. heapq.nsmallest keeps the best k, then only those rows become messages. This preserves the scoring formula and original ranking order.

## 4. Read the workload generator

The [existing benchmark](nexus/bench.py) creates one temporary cluster per invocation. Startup uses the helper from Lesson 5. The query function records elapsed time around each Find RPC. Waiting for the worker pool is included in overall throughput. A failed RPC aborts the run.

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

## Walk through the [complete program](nexus/lesson_benchmark.py)

**Line 1**  Import the process runner, command parser, JSON tools and median statistic.

```python
"""Alternate shard counts and summarize repeated end-to-end benchmark runs."""

import argparse
import json
import subprocess
import sys
from statistics import median
```

**Line 10**  Run nexus.bench in the active interpreter. Reverse the order in odd-numbered rounds. Decode three JSON lines and attach the trial and ingestion metadata to each retrieval measurement.

```python
def collect(rounds, docs, requests, clients):
    for trial in range(rounds):
        for shards in (1, 2) if trial % 2 == 0 else (2, 1):
            output = subprocess.check_output(
                [
                    sys.executable,
                    "-m",
                    "nexus.bench",
                    "--shards",
                    str(shards),
                    "--docs",
                    str(docs),
                    "--requests",
                    str(requests),
                    "--clients",
                    str(clients),
                ],
                text=True,
            )
            writes, lexical, hybrid = map(json.loads, output.splitlines())
            for row in (lexical, hybrid):
                yield {"trial": trial + 1, **writes, **row}
```

**Line 34**  Partition by shard count and weight before taking medians. Keep the latency percentiles separate so rare slow requests stay visible.

```python
def summarize(rows):
    for shards in (1, 2):
        for weight in (0, 0.6):
            group = [
                row
                for row in rows
                if row["shards"] == shards and row["weight"] == weight
            ]
            yield {
                "shards": shards,
                "weight": weight,
                **{
                    key: median(row[key] for row in group)
                    for key in ("qps", "p50_ms", "p95_ms", "p99_ms")
                },
            }
```

**Line 52**  Parse positive counts, collect each run and emit a JSON document containing the original rows and the summary. The defaults reproduce the workload used here.

```python
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name, n in {"rounds": 5, "docs": 1000, "requests": 600, "clients": 4}.items():
        parser.add_argument("--" + name, type=int, default=n)
    args = parser.parse_args()
    if min(vars(args).values()) < 1:
        parser.error("counts must be positive")
    rows = list(collect(**vars(args)))
    print(json.dumps({"runs": rows, "medians": list(summarize(rows))}, indent=2))


if __name__ == "__main__":
    main()
```

## Read the [tests](tests/test_lesson_benchmark.py)

The first test counts Protobuf constructor calls for a one-hit request with multiple candidates. The second confirms a lexical search never invokes Model.encode. The final test uses a deliberate outlier to distinguish a median from a mean. The existing BM25, semantic and distributed tests cover ranking equivalence.

```python
from unittest.mock import patch

from nexus import api_pb2 as pb
from nexus.lesson_benchmark import summarize
from nexus.lesson_semantic import collection, search


def test_only_winners_become_messages():
    index = collection()
    expected = search(index, "car", 0.6, k=7)
    assert len(expected) > 1
    with patch("nexus.index.pb.Hit", wraps=pb.Hit) as constructor:
        assert search(index, "car", 0.6, k=1) == expected[:1]
        assert constructor.call_count == 1


def test_lexical_skips_embedding():
    index = collection()
    with patch.object(index.model, "encode") as encode:
        assert search(index, "car", 0)[0].id == "A"
        encode.assert_not_called()


def test_medians_by_configuration():
    rows = [
        {"shards": n, "weight": w, "qps": x * n, "p50_ms": x, "p95_ms": x, "p99_ms": x}
        for n in (1, 2)
        for w in (0, 0.6)
        for x in (1, 90, 3)
    ]
    assert [r["qps"] for r in summarize(rows)] == [3, 3, 6, 6]
```

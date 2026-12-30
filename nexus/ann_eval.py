"""Compare FAISS candidates with exhaustive search on a fixed synthetic dataset."""

import json
from time import perf_counter

import numpy as np

from nexus.vectors import Graph


def measure(count=10000, dim=384, probes=100):
    rng = np.random.default_rng(42)
    data = rng.standard_normal((count + probes, dim), dtype=np.float32)
    data /= np.linalg.norm(data, axis=1, keepdims=True)
    rows, queries = data[:count], data[count:]
    graph = Graph(dim)
    start = perf_counter()
    for i, row in enumerate(rows):
        graph.put(i, row)
    build = perf_counter() - start
    reference = np.argsort(-(queries @ rows.T), axis=1)[:, :10]
    recalls = []
    latencies = []
    for query, truth in zip(queries, reference, strict=True):
        start = perf_counter()
        candidates = graph.candidates(query, 64)
        ranked = sorted(candidates, key=lambda i: -float(query @ rows[i]))[:10]
        latencies.append((perf_counter() - start) * 1000)
        recalls.append(len(set(ranked) & set(truth)) / 10)
    return {
        "rows": count,
        "dimensions": dim,
        "queries": probes,
        "candidates": 64,
        "build_s": round(build, 3),
        "mean_recall_at_10": round(float(np.mean(recalls)), 4),
        "p95_lookup_ms": round(float(np.percentile(latencies, 95)), 3),
    }


if __name__ == "__main__":
    print(json.dumps(measure(), indent=2))

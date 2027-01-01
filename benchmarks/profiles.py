"""Compare Find cost across posting lengths and query encoders on fresh clusters."""

import json
import platform
import sys
from collections import Counter
from itertools import batched
from time import perf_counter

import grpc
import numpy as np

from benchmarks.scifact import load
from nexus import api_pb2 as pb
from nexus.load import cluster
from nexus.vectors import MiniLM


def measure(api, pool, texts, weight):
    def find(text):
        start = perf_counter()
        try:
            hits = api.Find(
                pb.Query(text=text, k=10, semantic_weight=weight), timeout=5
            ).hits
            return ("OK" if hits else "EMPTY", 1000 * (perf_counter() - start))
        except grpc.RpcError as exc:
            return exc.code().name, None

    start = perf_counter()
    results = list(pool.map(find, texts))
    elapsed = perf_counter() - start
    samples = [ms for status, ms in results if status == "OK"]
    return {
        "weight": weight,
        "requests": len(results),
        "successes": len(samples),
        "errors": dict(Counter(status for status, _ in results if status != "OK")),
        "elapsed_s": round(elapsed, 4),
        "successful_per_s": round(len(samples) / elapsed, 1),
        **{
            f"p{p}_ms": round(float(np.percentile(samples, p)), 2) if samples else None
            for p in (50, 95, 99)
        },
    }


def populate(api, pool, docs):
    def insert(item):
        key, text = item
        # Setup only. A timed-out append may still publish. A replacement
        # with the identical ID and body leaves the same searchable corpus.
        for attempt in range(3):
            try:
                api.Upsert(pb.Document(id=key, text=text), timeout=10)
                return attempt
            except grpc.RpcError as exc:
                if exc.code() != grpc.StatusCode.DEADLINE_EXCEEDED or attempt == 2:
                    raise

    return sum(sum(pool.map(insert, batch)) for batch in batched(docs, 1000))


def experiment():
    docs, queries, _, test = load()
    clients = 24
    report = {
        "machine": platform.machine(),
        "system": platform.system(),
        "python": platform.python_version(),
        "clients": clients,
        "k": 10,
        "synthetic_docs": 100000,
        "scifact_docs": len(docs),
        "model": MiniLM.version,
        "profiles": {},
    }
    runs = report["profiles"]
    with cluster(clients) as (api, pool):
        report["synthetic_setup_retries"] = populate(
            api,
            pool,
            (
                (str(i), f"river district{i % 1000} city{i % 100} bridge item{i}")
                for i in range(report["synthetic_docs"])
            ),
        )
        for key, terms in (
            ("district", [f"district{i}" for i in range(1000)]),
            ("city", [f"city{i % 100}" for i in range(1000)]),
            ("river", ["river"] * 1000),
        ):
            runs[key] = measure(api, pool, terms, 0)
            print(key, runs[key], file=sys.stderr)
    print("Indexing SciFact", file=sys.stderr)
    with cluster(clients, "--model-dir", "data/minilm") as (api, pool):
        report["scifact_setup_retries"] = populate(api, pool, docs.items())
        texts = [queries[key] for key in test]
        runs["scifact_bm25"] = measure(api, pool, texts, 0)
        runs["scifact_hybrid"] = measure(api, pool, texts, 0.6)
        runs["scifact_tuned"] = measure(api, pool, texts, 0.2)
    return report


if __name__ == "__main__":
    result = experiment()
    print(json.dumps(result, indent=2))
    if any(run["errors"] for run in result["profiles"].values()):
        raise SystemExit(1)

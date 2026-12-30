# Lesson 14 · Mixed workload testing

## 1. Decide what is being measured

This test exercises a managed gateway and four replica processes on a single host. The layout contains two groups of two replicas. It uses the small LSA backend, lexical queries, loopback plaintext gRPC and SQLite. The separate Docker exercise in [Lesson 13](LESSON_13.md) verifies TLS, MiniLM and monitoring. Its latency is not measured here.

## 2. Reproduce the workload

Run the first command for a small smoke test. The second was used for the recorded run. The third checks the full suite. Every load run starts fresh processes and uses temporary storage.

```sh
.venv/bin/python -m nexus.load --docs 1000 --requests 500 --clients 24
.venv/bin/python -m nexus.load --docs 100000 --requests 20000 --clients 24
make check
```

The program loads 100,000 synthetic five-token documents. After ingestion it submits 20,000 requests through 24 worker threads. Every twentieth request rewrites an existing document. Two of every twenty are prefix lookups. The remaining seventeen are lexical searches for one of the district terms. The rewritten bodies are identical to the originals, so this measures the update path without altering relevance.

## 3. Inspect the measured results

### [benchmarks/replicated-load.json](benchmarks/replicated-load.json)

```json
{
  "documents": 100000,
  "clients": 24,
  "requests": 20000,
  "ingest_per_s": 4523.9,
  "elapsed_s": 10.936,
  "successful_per_s": 1828.8,
  "errors": {},
  "upsert": {
    "count": 1000,
    "p50_ms": 10.65,
    "p95_ms": 19.62,
    "p99_ms": 41.21
  },
  "suggest": {
    "count": 2000,
    "p50_ms": 10.18,
    "p95_ms": 21.17,
    "p99_ms": 34.4
  },
  "find": {
    "count": 17000,
    "p50_ms": 11.49,
    "p95_ms": 22.35,
    "p99_ms": 43.24
  }
}
```

The local run ingested about 4,524 documents per second. The measured phase lasted 10.936 s. The observed throughput of 1,828.8 successful operations per second includes all three methods. Of those, the 17,000 Find calls had a p95 of 22.35 ms. The error dictionary was empty. The program counts gRPC failures and empty Find results. It does not check every hit against a reference, so an error-free run alone cannot establish correctness.

This is a closed-loop run. Each worker waits before sending its next call, which can hide queueing under overload. Ingestion, startup and the initial warmup call are excluded. A short synthetic test on one machine gives no guarantee about long-term capacity, network partitions or geographic latency. Before claiming an SLO, repeat at several offered rates with realistic text and the deployment's authentication and vector settings, report resource use and run a sustained soak test.

### [nexus/load.py](nexus/load.py)

**Line 1**  Import standard timing and concurrency tools. Reuse the process launcher from Lesson 8. It selects unused loopback ports and registers cleanup.

```python
"""Mixed gRPC load against fresh replicated servers. Never contacts existing data."""

import argparse
import json
import tempfile
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from time import perf_counter

import grpc
import numpy as np

from nexus import api_pb2 as pb
from nexus import api_pb2_grpc as rpc
from nexus.bench import start
```

**Line 20**  Allocate separate databases, build a two-group JSON topology and start the journal gateway. The warmup call waits for a usable replica in each group.

```python
def run(docs, requests, clients):
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
        groups = {
            g: [start(stack, "--replica", f"{tmp}/{g}{i}.db") for i in range(2)]
            for g in ("east", "west")
        }
        config = Path(tmp) / "layout.json"
        config.write_text(json.dumps({"generation": "load", "groups": groups}))
        gateway = start(
            stack, "--journal", f"{tmp}/journal.db", "--topology", str(config)
        )
        channel = stack.enter_context(grpc.insecure_channel(gateway))
        api = rpc.SearchStub(channel)
        api.Find(pb.Query(text="warmup", k=1), timeout=5)
        pool = stack.enter_context(ThreadPoolExecutor(max_workers=clients))
```

**Line 36**  Construct deterministic bodies and wait for acknowledged writes in bounded batches of 1,000 futures. Measure ingestion separately.

```python
        def write(i):
            api.Upsert(
                pb.Document(
                    id=str(i),
                    text=f"river district{i % 1000} city{i % 100} bridge item{i}",
                ),
                timeout=10,
            )

        before = perf_counter()
        for offset in range(0, docs, 1000):
            list(pool.map(write, range(offset, min(offset + 1000, docs))))
        ingestion = perf_counter() - before
```

**Line 50**  Choose the method from the request index. The multiplier spreads IDs across the collection. Time synchronous RPCs and classify failures by method and status.

```python
        def request(i):
            name = "upsert" if i % 20 == 0 else "suggest" if i % 10 == 1 else "find"
            start_time = perf_counter()
            try:
                if name == "upsert":
                    write((i * 7919) % docs)
                elif name == "suggest":
                    api.Suggest(pb.Query(text="district", k=10), timeout=5)
                else:
                    term = (i * 7919) % docs
                    response = api.Find(
                        pb.Query(text=f"district{term % 1000}", k=10), timeout=5
                    )
                    if not response.hits:
                        return name, "EMPTY", 0
                return name, "OK", 1000 * (perf_counter() - start_time)
            except grpc.RpcError as exc:
                return name, exc.code().name, 0
```

**Line 69**  Collect successful timings per operation. Count unsuccessful calls separately. Compute percentiles over successful samples and throughput over the entire measured interval.

```python
        samples = defaultdict(list)
        errors = Counter()
        before = perf_counter()
        for offset in range(0, requests, 1000):
            for name, status, ms in pool.map(
                request, range(offset, min(offset + 1000, requests))
            ):
                if status == "OK":
                    samples[name].append(ms)
                else:
                    errors[f"{name}:{status}"] += 1
        elapsed = perf_counter() - before
        result = {
            "documents": docs,
            "clients": clients,
            "requests": requests,
            "ingest_per_s": round(docs / ingestion, 1),
            "elapsed_s": round(elapsed, 3),
            "successful_per_s": round((requests - sum(errors.values())) / elapsed, 1),
            "errors": dict(errors),
        }
        for name, times in samples.items():
            result[name] = {
                "count": len(times),
                **{
                    f"p{p}_ms": round(float(np.percentile(times, p)), 2)
                    for p in (50, 95, 99)
                },
            }
        return result
```

**Line 101**  Reject nonpositive counts, print machine-readable JSON and return a failing exit code when errors occur.

```python
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key, value in {"docs": 10000, "requests": 2000, "clients": 16}.items():
        parser.add_argument("--" + key, type=int, default=value)
    args = parser.parse_args()
    if min(vars(args).values()) < 1:
        parser.error("use positive counts")
    report = run(**vars(args))
    print(json.dumps(report, indent=2))
    if report["errors"]:
        raise SystemExit(1)
```

## 4. Maintain the evidence

The CI workflow now installs the optional vector dependencies and verifies the pinned model before executing tests. It validates both Compose configurations and runs the original container smoke test. It needs network access for packages, images and model artifacts. The separate managed stack was verified locally. No remote CI run is implied.

### [.github/workflows/check.yaml](.github/workflows/check.yaml)

```yaml
name: Nexus checks
on: [push, pull_request]
permissions:
  contents: read
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.13"
      - run: make setup
      - run: .venv/bin/python -m pip install -r requirements-vector.txt
      - run: .venv/bin/python -m nexus.vectors
      - run: make check
      - run: docker compose -f compose.managed.yaml --profile monitoring config --quiet
      - run: docker compose config --quiet
      - run: docker build -t nexus-search:local .
      - run: docker compose up -d --no-build --wait --wait-timeout 60
      - run: .venv/bin/python -m nexus.client find probe
      - if: always()
        run: docker compose down
```

A defensible résumé bullet is “Built a replicated Python/gRPC search service with journal replay and online resharding. Tested 100,000 synthetic documents and 20,000 mixed operations on a local five-process cluster, observing 22.35 ms p95 lexical search latency.” Keep the dataset and test conditions visible when quoting the figure.

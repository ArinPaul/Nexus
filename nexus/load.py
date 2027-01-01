"""Mixed gRPC load against fresh replicated servers. Never contacts existing data."""

import argparse
import json
import tempfile
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from pathlib import Path
from time import perf_counter

import grpc
import numpy as np

from nexus import api_pb2 as pb
from nexus import api_pb2_grpc as rpc
from nexus.bench import start


@contextmanager
def cluster(clients, *replica_args):
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
        groups = {
            g: [
                start(stack, "--replica", f"{tmp}/{g}{i}.db", *replica_args)
                for i in range(2)
            ]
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

        yield api, pool


def run(docs, requests, clients):
    with cluster(clients) as (api, pool):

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

"""Repeatable closed-loop benchmark against disposable server processes."""

import argparse
import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from tempfile import TemporaryDirectory

import grpc
import numpy as np

from nexus import api_pb2 as pb
from nexus import api_pb2_grpc as rpc


def start(stack, *args):
    proc = subprocess.Popen(
        [sys.executable, "-m", "nexus.server", "--listen", "127.0.0.1:0", *args],
        stdout=subprocess.PIPE,
        text=True,
    )
    stack.callback(proc.wait)
    stack.callback(proc.terminate)
    line = proc.stdout.readline()
    if not line:
        raise RuntimeError("server failed to start")
    return "127.0.0.1:" + line.split()[-1]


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


def main():
    parser = argparse.ArgumentParser()
    for key, n in {"shards": 2, "docs": 1000, "requests": 600, "clients": 4}.items():
        parser.add_argument("--" + key, type=int, default=n)
    args = parser.parse_args()
    if min(vars(args).values()) < 1:
        parser.error("counts must be positive")
    with TemporaryDirectory() as folder, ExitStack() as stack:
        targets = [start(stack, "--db", f"{folder}/{i}.db") for i in range(args.shards)]
        target = start(stack, "--shards", *targets)
        with grpc.insecure_channel(target) as channel:
            run(rpc.SearchStub(channel), args)


if __name__ == "__main__":
    main()

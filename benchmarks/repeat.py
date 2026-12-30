"""Alternate shard counts and summarize repeated end-to-end benchmark runs."""

import argparse
import json
import subprocess
import sys
from statistics import median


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

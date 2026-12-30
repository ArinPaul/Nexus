"""Trace global BM25 scoring on a disposable two-shard gRPC cluster."""

import argparse
from contextlib import ExitStack
from tempfile import TemporaryDirectory

import grpc

from nexus import api_pb2 as pb
from nexus import api_pb2_grpc as rpc
from nexus.bench import start
from nexus.index import Index, order, prepare
from nexus.lesson_bm25 import DOCUMENTS
from nexus.model import Model
from nexus.server import route


def combine(parts):
    total = pb.Stats()
    for part in parts:
        total.count += part.count
        total.tokens += part.tokens
        for word, count in part.df.items():
            total.df[word] += count
    return total


def scores(hits):
    return "  ".join(f"{hit.id}={hit.score:.6f}" for hit in hits) or "(none)"


def replay(label, query, shards, statistics):
    candidates = []
    for i, (shard, stats) in enumerate(zip(shards, statistics, strict=True)):
        plan = pb.Plan(query=query, stats=stats)
        hits = shard.Rank(plan, timeout=4).hits
        print(f"{label} shard {i}: {scores(hits)}")
        candidates.extend(hits)
    best = sorted(candidates, key=order)[: query.k]
    print(f"{label} merge: {scores(best)}")
    return best


def trace(client, shards, query):
    reference = Index(Model("corpus.txt"))
    for key, text in DOCUMENTS.items():
        client.Upsert(pb.Document(id=key, text=text), timeout=4)
        reference.put(key, prepare(text))
        print(f"{key} -> shard {route(key, len(shards))}  {text}")

    parts = [shard.Describe(query, timeout=4) for shard in shards]
    total = combine(parts)
    for name, stats in [*enumerate(parts), ("global", total)]:
        df = dict(sorted(stats.df.items()))
        print(f"{name}: N={stats.count} tokens={stats.tokens} df={df}")

    # Replay the two scoring choices on the same read-only collection.
    replay("Local", query, shards, parts)
    best = replay("Global", query, shards, [total] * len(shards))
    actual = client.Find(query, timeout=4)
    expected = reference.rank(query, reference.stats(query.text))
    if list(actual.hits) != expected or list(actual.hits) != best:
        raise AssertionError("Coordinator, global merge and single index disagree")
    print(f"Coordinator: {scores(actual.hits)}")
    print("Verified against the global merge and a single index.")
    return actual


def run(query):
    with TemporaryDirectory() as folder, ExitStack() as stack:
        first = start(stack, "--db", f"{folder}/first.db")
        second_server = stack.enter_context(ExitStack())
        second = start(second_server, "--db", f"{folder}/second.db")
        gateway = start(stack, "--shards", first, second)

        def connect(target):
            return stack.enter_context(grpc.insecure_channel(target))

        client = rpc.SearchStub(connect(gateway))
        shards = [rpc.PartitionStub(connect(addr)) for addr in (first, second)]
        result = trace(client, shards, query)

        second_server.close()
        try:
            client.Find(query, timeout=4)
        except grpc.RpcError as exc:
            if exc.code() != grpc.StatusCode.UNAVAILABLE:
                raise
            print("Shard 1 stopped: UNAVAILABLE (no partial response)")
        else:
            raise AssertionError("Search succeeded with a missing shard")
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("query", nargs="?", default="apple banana")
    parser.add_argument("-k", type=int, default=3)
    args = parser.parse_args()
    if not 1 <= args.k <= 100 or len(args.query) > 512:
        parser.error("use k from 1 to 100 and at most 512 characters")
    try:
        prepare(args.query)
    except ValueError as exc:
        parser.error(str(exc))
    run(pb.Query(text=args.query, k=args.k))


if __name__ == "__main__":
    main()

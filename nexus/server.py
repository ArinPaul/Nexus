"""Run a persistent partition or a stateless search coordinator."""

import argparse
import hashlib
import heapq
import logging
import signal
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from time import monotonic

import grpc

from nexus import api_pb2 as pb
from nexus import api_pb2_grpc as rpc
from nexus import metrics, transport
from nexus.index import Index, order, prepare, query_vector
from nexus.model import Model
from nexus.vectors import MiniLM


def validate(ctx, request):
    if isinstance(request, pb.Document):
        if not request.id.strip() or len(request.id) > 128 or len(request.text) > 65536:
            ctx.abort(grpc.StatusCode.INVALID_ARGUMENT, "invalid ID or document size")
    elif not (
        1 <= request.k <= 100
        and 0 <= request.semantic_weight <= 1
        and len(request.text) <= 512
    ):
        ctx.abort(
            grpc.StatusCode.INVALID_ARGUMENT,
            "check k, semantic weight and query length",
        )
    try:
        return prepare(request.text)
    except ValueError as exc:
        ctx.abort(grpc.StatusCode.INVALID_ARGUMENT, str(exc))


class Shard(rpc.PartitionServicer):
    def __init__(self, database, corpus, model_dir=None, ann=False):
        self.lock = threading.Lock()
        self.index = Index(MiniLM(model_dir) if model_dir else Model(corpus), ann)
        self.db = sqlite3.connect(database, check_same_thread=False)
        if (
            type(self) is Shard
            and self.db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='watermark'"
            ).fetchone()
        ):
            self.db.close()
            raise ValueError("managed database requires --replica")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS docs(id TEXT PRIMARY KEY, body TEXT NOT NULL)"
        )
        for key, body in self.db.execute("SELECT id, body FROM docs"):
            self.index.put(key, prepare(body), body)

    def Put(self, doc, ctx):
        counts = validate(ctx, doc)
        vector = self.index.embed(counts, doc.text)
        with self.lock:
            try:
                with self.db:
                    self.db.execute(
                        "INSERT OR REPLACE INTO docs VALUES (?,?)", (doc.id, doc.text)
                    )
            except sqlite3.Error:
                logging.getLogger(__name__).exception("write failed")
                ctx.abort(grpc.StatusCode.INTERNAL, "storage failure")
            self.index.put(doc.id, counts, vector=vector)
        return pb.Ack()

    def read_index(self, ctx):
        return self.index

    def Describe(self, q, ctx):
        with self.lock:
            return self.read_index(ctx).stats(q.text)

    def Rank(self, plan, ctx):
        q = plan.query
        terms = validate(ctx, q)
        vector = None
        if q.semantic_weight:
            # Only retain the encoder. Replay can swap the two index buffers
            # during inference, so check the stream and position again below.
            with self.lock:
                model = self.read_index(ctx).model
            vector = query_vector(model, q, terms)
        with self.lock:
            index = self.read_index(ctx)
            hits = index.rank_prepared(q, plan.stats, terms, vector)
        return pb.Results(hits=hits)

    def Prefix(self, q, ctx):
        with self.lock:
            return pb.Words(
                terms=self.read_index(ctx).trie.suggest(q.text.casefold(), q.k)
            )

    def close(self):
        self.db.close()


def route(key, size):
    return (
        int.from_bytes(hashlib.blake2b(key.encode(), digest_size=8).digest(), "big")
        % size
    )


class Coordinator(rpc.SearchServicer):
    def __init__(self, targets, shard_tls_dir=None):
        if len(set(targets)) != len(targets):
            raise ValueError("duplicate shard address")
        self.channels = [transport.channel(t, shard_tls_dir) for t in targets]
        self.shards = [rpc.PartitionStub(ch) for ch in self.channels]
        self.pool = ThreadPoolExecutor(max_workers=32)
        self.write_lock = threading.Lock()
        self.epoch = 0

    def call(self, ctx, method, req, end, shards=None):
        def invoke(shard):
            remaining = min(ctx.time_remaining(), end - monotonic())
            if remaining <= 0:
                raise TimeoutError
            return getattr(shard, method)(req, timeout=remaining)

        try:
            return list(self.pool.map(invoke, shards or self.shards))
        except TimeoutError:
            ctx.abort(grpc.StatusCode.DEADLINE_EXCEEDED, "query budget exhausted")
        except grpc.RpcError as exc:
            ctx.abort(exc.code(), "partition " + method + " failed")

    def Upsert(self, doc, ctx):
        validate(ctx, doc)
        target = self.shards[route(doc.id, len(self.shards))]
        end = monotonic() + 3
        with self.write_lock:
            self.epoch += 1
            return self.call(ctx, "Put", doc, end, [target])[0]

    def Find(self, q, ctx):
        return self.find(q, ctx, self.call)

    def find(self, q, ctx, call, *, pinned=False):
        validate(ctx, q)
        end = monotonic() + 3
        # Detect writes between the two rounds without serializing reads.
        for _ in range(3):
            if not pinned:
                with self.write_lock:
                    start = self.epoch
            parts = call(ctx, "Describe", q, end)
            if len({s.model for s in parts}) != 1:
                ctx.abort(
                    grpc.StatusCode.FAILED_PRECONDITION, "inconsistent training corpora"
                )
            stats = pb.Stats()
            for part in parts:
                stats.count += part.count
                stats.tokens += part.tokens
                for term, df in part.df.items():
                    stats.df[term] += df
            if not pinned and start != self.epoch:
                metrics.RETRIES.inc()
                continue
            # A write could populate an empty index before Rank.
            if not stats.count:
                return pb.Results()
            groups = call(ctx, "Rank", pb.Plan(query=q, stats=stats), end)
            if pinned or start == self.epoch:
                return pb.Results(
                    hits=heapq.nsmallest(
                        q.k, (h for group in groups for h in group.hits), key=order
                    )
                )
        ctx.abort(grpc.StatusCode.ABORTED, "concurrent updates, retry")

    def Suggest(self, q, ctx):
        return self.suggest(q, ctx, self.call)

    def suggest(self, q, ctx, call):
        validate(ctx, q)
        groups = call(ctx, "Prefix", q, monotonic() + 3)
        return pb.Words(
            terms=sorted({t for group in groups for t in group.terms})[: q.k]
        )

    def close(self):
        self.pool.shutdown()
        for channel in self.channels:
            channel.close()


def serve(service, address, tls_dir=None, qps=0, writers=()):
    server = grpc.server(
        ThreadPoolExecutor(max_workers=getattr(service, "rpc_workers", 16)),
        interceptors=[metrics.Monitor(qps, writers)],
        maximum_concurrent_rpcs=64,
        options=[("grpc.so_reuseport", 0)],
    )
    if isinstance(service, rpc.PartitionServicer):
        rpc.add_PartitionServicer_to_server(service, server)
    else:
        rpc.add_SearchServicer_to_server(service, server)
    port = transport.listen(server, address, tls_dir)
    server.start()
    return server, port


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--listen", required=True)
    parser.add_argument("--corpus", default="corpus.txt")
    parser.add_argument("--tls-dir", help="listener identity and trusted client roots")
    parser.add_argument(
        "--shard-tls-dir", help="coordinator identity for outbound RPCs"
    )
    parser.add_argument("--model-dir")
    parser.add_argument("--ann", action="store_true")
    parser.add_argument("--metrics", help="private Prometheus bind address")
    parser.add_argument("--qps", type=int, default=0)
    parser.add_argument("--writer-cn", action="append", default=[])
    parser.add_argument("--journal")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--db")
    mode.add_argument("--replica")
    mode.add_argument("--topology")
    mode.add_argument("--shards", nargs="+")
    args = parser.parse_args()
    coordinator = args.shards or args.topology
    if args.qps < 0 or (args.writer_cn and (not coordinator or not args.tls_dir)):
        parser.error(
            "qps must be nonnegative and writer identities require coordinator TLS"
        )
    if not coordinator and args.shard_tls_dir is not None:
        parser.error("--shard-tls-dir applies only to the coordinator")
    if coordinator and (args.tls_dir is None) != (args.shard_tls_dir is None):
        parser.error("provide both TLS directories or neither for the coordinator")
    if bool(args.journal) != bool(args.topology):
        parser.error("provide --journal with --topology")
    if args.topology:
        from nexus.managed import Managed

        service = Managed(args.journal, args.topology, args.shard_tls_dir)
    elif args.shards:
        service = Coordinator(args.shards, args.shard_tls_dir)
    else:
        from nexus.replica import Replica

        factory = Replica if args.replica else Shard
        service = factory(
            args.replica or args.db, args.corpus, args.model_dir, args.ann
        )
    if args.metrics:
        metrics.expose(args.metrics)
    server, port = serve(service, args.listen, args.tls_dir, args.qps, args.writer_cn)
    stop = threading.Event()
    reload_event = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    if args.topology:
        signal.signal(signal.SIGHUP, lambda *_: reload_event.set())
    print(type(service).__name__, "listening on", port, flush=True)
    try:
        while not stop.wait(0.1):
            if args.topology:
                if reload_event.is_set():
                    reload_event.clear()
                    try:
                        service.reload()
                    except (ValueError, KeyError, TypeError, OSError):
                        logging.getLogger(__name__).exception("rejected topology")
                service.tick()
    finally:
        server.stop(4).wait()
        service.close()


if __name__ == "__main__":
    main()

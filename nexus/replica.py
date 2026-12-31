"""A shard owned by exactly one generation of one write journal."""

import threading

import grpc

from nexus import api_pb2 as pb
from nexus.index import Index
from nexus.server import Shard, validate


class Replica(Shard):
    def __init__(self, *args):
        super().__init__(*args)
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS watermark(stream TEXT, pos INTEGER)"
        )
        row = self.db.execute("SELECT stream,pos FROM watermark").fetchone()
        if not row and self.index.length:
            self.close()
            raise ValueError("replicas require a new or previously managed database")
        self.stream, self.position = row or ("", 0)
        self.healthy = True
        self.apply_lock = threading.Lock()
        self.retained = None
        self.delta = []
        # Both buffers start at the durable watermark. Reuse embeddings on restart.
        self.spare = Index(self.index.model, self.index.graph is not None)
        for key, counts in self.index.forward.items():
            self.spare.put(key, counts, vector=self.index.vectors[key])

    def Put(self, doc, ctx):
        ctx.abort(grpc.StatusCode.PERMISSION_DENIED, "use the managed coordinator")

    def Apply(self, batch, ctx):
        if not batch.stream:
            ctx.abort(grpc.StatusCode.INVALID_ARGUMENT, "stream required")
        with self.apply_lock:
            if not self.healthy:
                ctx.abort(grpc.StatusCode.UNAVAILABLE, "restart to rebuild index")
            if self.stream and self.stream != batch.stream:
                ctx.abort(grpc.StatusCode.FAILED_PRECONDITION, "wrong replica stream")
            if not self.stream:
                with self.db:
                    self.db.execute(
                        "INSERT INTO watermark VALUES (?,0)", (batch.stream,)
                    )
                self.stream = batch.stream
            if batch.position > self.position:
                if batch.previous != self.position:
                    ctx.abort(grpc.StatusCode.ABORTED, "gap in stream")
                prepared = []
                for doc in batch.docs:
                    counts = validate(ctx, doc)
                    prepared.append(
                        (doc.id, counts, self.index.embed(counts, doc.text))
                    )
                with self.db:
                    self.db.executemany(
                        "INSERT OR REPLACE INTO docs VALUES (?,?)",
                        [(d.id, d.text) for d in batch.docs],
                    )
                    self.db.execute("UPDATE watermark SET pos=?", (batch.position,))
                # Recycle only the older buffer. The gateway fences reuse while
                # a query still needs it. Readers can use the current index
                # throughout encoding, disk I/O and construction of the next one.
                with self.lock:
                    self.retained = None
                    self.spare.model = self.index.model
                try:
                    for key, counts, vector in self.delta + prepared:
                        self.spare.put(key, counts, vector=vector)
                except Exception:
                    with self.lock:
                        self.healthy = False
                    raise
                with self.lock:
                    self.index, self.spare = self.spare, self.index
                    self.retained, self.position = self.position, batch.position
                    self.delta = prepared
            progress = pb.Progress(
                position=self.position, model=self.index.model.version
            )
            if self.retained is not None:
                progress.retained = self.retained
            return progress

    def read_index(self, ctx):
        metadata = dict(ctx.invocation_metadata())
        if self.healthy and self.stream and metadata.get("nexus-stream") == self.stream:
            pos = metadata.get("nexus-position")
            if pos == str(self.position):
                return self.index
            if self.retained is not None and pos == str(self.retained):
                return self.spare
        ctx.abort(grpc.StatusCode.UNAVAILABLE, "replica not at requested position")

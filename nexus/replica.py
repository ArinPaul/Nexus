"""A shard owned by exactly one generation of one write journal."""

import grpc

from nexus import api_pb2 as pb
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

    def Put(self, doc, ctx):
        ctx.abort(grpc.StatusCode.PERMISSION_DENIED, "use the managed coordinator")

    def Apply(self, batch, ctx):
        if not batch.stream:
            ctx.abort(grpc.StatusCode.INVALID_ARGUMENT, "stream required")
        with self.lock:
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
                # A failed in-memory mutation must never expose a half-applied batch.
                self.healthy = False
                for key, counts, vector in prepared:
                    self.index.put(key, counts, vector=vector)
                self.position = batch.position
                self.healthy = True
            return pb.Progress(position=self.position, model=self.index.model.version)

    def check_read(self, ctx):
        metadata = dict(ctx.invocation_metadata())
        if (
            not self.healthy
            or metadata.get("nexus-stream") != self.stream
            or metadata.get("nexus-position") != str(self.position)
        ):
            ctx.abort(grpc.StatusCode.UNAVAILABLE, "replica not at requested position")

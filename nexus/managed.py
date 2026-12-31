"""Single-writer journal, ordered replica replay and online generation changes."""

import fcntl
import hashlib
import json
import logging
import re
import sqlite3
import threading
import uuid
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from time import monotonic

import grpc

from nexus import api_pb2 as pb
from nexus import api_pb2_grpc as rpc
from nexus import metrics, transport
from nexus.server import Coordinator, validate

LOG = logging.getLogger(__name__)


def owner(key, members):
    def score(member):
        return hashlib.blake2b(f"{key}\0{member}".encode(), digest_size=16).digest()

    return max(members, key=score)


def topology(path):
    spec = json.loads(Path(path).read_text())
    groups = spec["groups"]
    if not isinstance(groups, dict) or not groups:
        raise ValueError("expected named groups")
    for name in [spec["generation"], *groups]:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name):
            raise ValueError("invalid generation or group")
    endpoints = set()
    for targets in groups.values():
        if not isinstance(targets, list) or len(targets) < 2:
            raise ValueError("each group needs at least two dedicated replicas")
        for target in targets:
            if not isinstance(target, str) or not target or target in endpoints:
                raise ValueError("invalid or duplicate address")
            endpoints.add(target)
    return spec


class Member:
    def __init__(self, group, address, tls):
        self.group = group
        self.address = address
        self.channel = transport.channel(address, tls)
        self.stub = rpc.PartitionStub(self.channel)
        self.pos = -1
        self.retained = None
        self.model = None
        self.stop = False
        self.thread = threading.Thread(target=self.replay, daemon=True)
        self.lag = metrics.LAG.labels(group.stream, address)

    def serves(self, position):
        return self.model == self.group.hub.model and position in (
            self.pos,
            self.retained,
        )

    def limit(self):
        hub = self.group.hub
        # Catch-up must land on the published boundary before staging the
        # next round. A recovering member may have missed several batches.
        return hub.visible if self.pos < hub.visible else hub.target

    def replay(self):
        group = self.group
        hub = group.hub
        while True:
            with hub.changed:
                if self.stop:
                    return
                self.lag.set(hub.epoch - self.pos)
                if self.pos == self.limit():
                    hub.changed.wait_for(
                        lambda: self.stop or self.pos != self.limit(), timeout=1
                    )
                    if self.stop:
                        return
                rows = []
                if 0 <= self.pos < self.limit():
                    rows = hub.db.execute(
                        "SELECT seq,id,body FROM events WHERE seq>? AND seq<=? ORDER BY seq LIMIT 8",
                        (self.pos, self.limit()),
                    ).fetchall()
            batch = pb.Batch(stream=group.stream)
            if rows:
                batch.previous = self.pos
                batch.position = rows[-1][0]
                for _, key, text in rows:
                    if owner(key, group.names) == group.name:
                        batch.docs.add(id=key, text=text)
            try:
                reply = self.stub.Apply(batch, timeout=4)
                with hub.changed:
                    if reply.position > hub.epoch:
                        raise ValueError("replica ahead of journal")
                    self.model = reply.model
                    self.pos = reply.position
                    self.retained = (
                        reply.retained if reply.HasField("retained") else None
                    )
                    hub.advance()
                    hub.changed.notify_all()
            except (grpc.RpcError, ValueError) as exc:
                with hub.changed:
                    if self.pos != -1:
                        LOG.warning("replica unavailable %s: %s", group.stream, exc)
                    # A slow Apply does not invalidate the last known readable
                    # buffer. Reads still have to pass the replica's exact fence.
                    if (
                        not isinstance(exc, grpc.RpcError)
                        or exc.code() != grpc.StatusCode.DEADLINE_EXCEEDED
                    ):
                        self.pos = -1
                        self.retained = None
                    if not self.stop:
                        hub.changed.wait(timeout=0.25)


class Group:
    def __init__(self, hub, spec, name):
        self.hub, self.name = hub, name
        self.names = tuple(spec["groups"])
        layout = hashlib.sha256(
            json.dumps(spec["groups"], sort_keys=True).encode()
        ).hexdigest()[:16]
        self.stream = f"{hub.identity}/{spec['generation']}/{layout}/{name}"
        self.members = [Member(self, addr, hub.tls) for addr in spec["groups"][name]]

    def read(self, method, request, timeout, pos):
        end = monotonic() + timeout
        with self.hub.changed:
            ready = [m for m in self.members if m.serves(pos)]
        if not ready:
            raise Behind()
        meta = (("nexus-stream", self.stream), ("nexus-position", str(pos)))
        for i, member in enumerate(ready):
            try:
                if member is not self.members[0]:
                    metrics.FAILOVERS.inc()
                budget = max(0.001, (end - monotonic()) / (len(ready) - i))
                return getattr(member.stub, method)(
                    request, timeout=budget, metadata=meta
                )
            except grpc.RpcError as exc:
                if exc.code() not in (
                    grpc.StatusCode.UNAVAILABLE,
                    grpc.StatusCode.DEADLINE_EXCEEDED,
                ) or i + 1 == len(ready):
                    raise


@dataclass(frozen=True)
class PinnedGroup:
    group: Group
    position: int

    def Describe(self, request, timeout):
        return self.group.read("Describe", request, timeout, self.position)

    def Rank(self, request, timeout):
        return self.group.read("Rank", request, timeout, self.position)

    def Prefix(self, request, timeout):
        return self.group.read("Prefix", request, timeout, self.position)


class Behind(Exception):
    pass


def members(groups):
    return [m for g in groups for m in g.members]


class Managed(Coordinator):
    # Reserve capacity for reads even if slow replication ties up writers.
    rpc_workers = 48

    def __init__(self, journal, config, tls=None):
        spec = topology(config)
        self.config, self.tls = config, tls
        self.guard = Path(str(journal) + ".lock").open("a")  # noqa: SIM115
        try:
            fcntl.flock(self.guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.guard.close()
            raise
        super().__init__([])
        self.changed = threading.Condition(self.write_lock)
        self.db = sqlite3.connect(journal, check_same_thread=False)
        self.db.executescript("""
        PRAGMA journal_mode=WAL;
        PRAGMA synchronous=FULL;
        CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY,id TEXT,body TEXT);
        CREATE TABLE IF NOT EXISTS state(id TEXT,active TEXT, model TEXT);
        """)
        row = self.db.execute("SELECT * FROM state").fetchone()
        if not row:
            with self.db:
                self.db.execute(
                    "INSERT INTO state VALUES(?,?,NULL)",
                    (uuid.uuid4().hex, json.dumps(spec)),
                )
            row = self.db.execute("SELECT * FROM state").fetchone()
        self.identity, stored, self.model = row
        self.spec = json.loads(stored)
        self.epoch = self.db.execute(
            "SELECT coalesce(max(seq),0) FROM events"
        ).fetchone()[0]
        self.pending = None
        self.retired = []
        # On restart, first recover the durable head. An older in-memory
        # snapshot may no longer exist on a restarted replica.
        self.visible = self.target = self.epoch
        self.pins = Counter()
        self.write_slots = threading.BoundedSemaphore(32)
        self.append_lock = threading.Lock()
        # Keep journal fsync and the queue of appending writers outside the
        # condition used to pin reads. WAL permits a separate replay connection.
        self.writer = sqlite3.connect(journal, check_same_thread=False)
        self.writer.execute("PRAGMA synchronous=FULL")
        self.shards = self.launch(self.spec)
        try:
            self.reload()
        except Exception:
            self.close()
            raise

    def launch(self, spec):
        groups = [Group(self, spec, name) for name in sorted(spec["groups"])]
        for member in members(groups):
            member.thread.start()
        return groups

    def reload(self):
        spec = topology(self.config)
        with self.changed:
            if spec == self.spec:
                if self.pending:
                    self.retired.extend(self.pending[1])
                    self.pending = None
                return
            if self.pending:
                raise ValueError("migration already active")
            current = {a for group in self.spec["groups"].values() for a in group}
            if spec["generation"] == self.spec["generation"] or any(
                current.intersection(group) for group in spec["groups"].values()
            ):
                raise ValueError("use a new generation with fresh dedicated addresses")
            self.pending = (spec, self.launch(spec))

    def tick(self):
        with self.changed:
            metrics.READY.set(int(bool(self.ready())))
            metrics.SNAPSHOT_LAG.set(self.epoch - self.visible)
            draining = []
            if not self.pins and self.retired:
                draining, self.retired = self.retired, []
        if draining:
            self.shutdown_groups(draining)
        with self.changed:
            if not self.model:
                versions = {
                    m.model for m in members(self.shards) if m.pos == self.epoch
                }
                if len(versions) == 1 and all(
                    any(m.pos == self.epoch for m in g.members) for g in self.shards
                ):
                    self.model = versions.pop()
                    with self.db:
                        self.db.execute("UPDATE state SET model=?", (self.model,))
                    self.changed.notify_all()
            if not self.pending:
                return
            spec, groups = self.pending
            if not self.model or not all(
                m.pos == self.epoch and m.model == self.model for m in members(groups)
            ):
                return
            with self.db:
                self.db.execute("UPDATE state SET active=?", (json.dumps(spec),))
            self.retired.extend(self.shards)
            self.spec, self.shards, self.pending = spec, groups, None
            self.visible = self.target = self.epoch
            self.changed.notify_all()
            metrics.CUTOVERS.inc()
            LOG.info("active generation %s", spec["generation"])

    def advance(self):
        """Called under changed. Never overwrite a pinned previous index."""
        if self.target > self.visible and all(
            any(m.pos == self.target and m.model == self.model for m in group.members)
            for group in self.shards
        ):
            self.visible = self.target
        if self.visible == self.target and not any(
            pos < self.visible for pos in self.pins
        ):
            self.target = min(self.epoch, self.visible + 8)

    def ready(self):
        return self.model and all(
            any(m.serves(self.visible) for m in group.members) for group in self.shards
        )

    def Upsert(self, doc, ctx):
        validate(ctx, doc)
        end = monotonic() + min(ctx.time_remaining(), 4)
        if not self.write_slots.acquire(blocking=False):
            ctx.abort(grpc.StatusCode.RESOURCE_EXHAUSTED, "too many pending writes")
        try:
            return self.append_and_wait(doc, ctx, end)
        finally:
            self.write_slots.release()

    def append_and_wait(self, doc, ctx, end):
        # Serialize commit and head announcement together, but release the
        # append lock before waiting for replication.
        with self.append_lock:
            if not self.model:
                ctx.abort(grpc.StatusCode.UNAVAILABLE, "initializing replicas")
            if monotonic() >= end:
                ctx.abort(grpc.StatusCode.DEADLINE_EXCEEDED, "waiting for journal")
            with self.writer:
                cursor = self.writer.execute(
                    "INSERT INTO events(id,body) VALUES(?,?)", (doc.id, doc.text)
                )
            position = cursor.lastrowid
            with self.changed:
                self.epoch = position
                self.advance()
                self.changed.notify_all()
        with self.changed:
            while self.visible < position:
                left = end - monotonic()
                if left <= 0:
                    ctx.abort(
                        grpc.StatusCode.DEADLINE_EXCEEDED,
                        "journaled, replication pending",
                    )
                self.changed.wait(left)
        return pb.Ack()

    def read(self, query, ctx, *, search):
        with self.changed:
            if not self.changed.wait_for(
                self.ready, timeout=min(2, ctx.time_remaining())
            ):
                ctx.abort(grpc.StatusCode.UNAVAILABLE, "waiting for readable replicas")
            position = self.visible
            groups = [PinnedGroup(g, position) for g in self.shards]
            self.pins[position] += 1

        def call(ctx, method, req, end):
            return self.call(ctx, method, req, end, groups)

        try:
            if search:
                return self.find(query, ctx, call, pinned=True)
            return self.suggest(query, ctx, call)
        except Behind:
            ctx.abort(grpc.StatusCode.UNAVAILABLE, "no replica for the pinned position")
        finally:
            with self.changed:
                self.pins[position] -= 1
                if not self.pins[position]:
                    del self.pins[position]
                    self.advance()
                    self.changed.notify_all()

    def Find(self, q, ctx):
        return self.read(q, ctx, search=True)

    def Suggest(self, q, ctx):
        return self.read(q, ctx, search=False)

    def shutdown_groups(self, groups):
        with self.changed:
            for m in members(groups):
                m.stop = True
            self.changed.notify_all()
        for m in members(groups):
            m.channel.close()
            m.thread.join()
            metrics.LAG.remove(m.group.stream, m.address)

    def close(self):
        super().close()
        self.shutdown_groups(
            self.shards + self.retired + (self.pending[1] if self.pending else [])
        )
        self.writer.close()
        self.db.close()
        self.guard.close()

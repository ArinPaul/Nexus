"""Single-writer journal, ordered replica replay and online generation changes."""

import fcntl
import hashlib
import json
import logging
import re
import sqlite3
import threading
import uuid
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
        self.model = None
        self.stop = False
        self.thread = threading.Thread(target=self.replay, daemon=True)
        self.lag = metrics.LAG.labels(group.stream, address)

    def replay(self):
        group = self.group
        hub = group.hub
        while True:
            with hub.changed:
                if self.stop:
                    return
                self.lag.set(hub.epoch - self.pos)
                if self.pos == hub.epoch:
                    hub.changed.wait_for(
                        lambda: self.stop or self.pos != hub.epoch, timeout=1
                    )
                    if self.stop:
                        return
                rows = []
                if 0 <= self.pos < hub.epoch:
                    rows = hub.db.execute(
                        "SELECT seq,id,body FROM events WHERE seq>? ORDER BY seq LIMIT 8",
                        (self.pos,),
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
                    if self.pos != reply.position:
                        self.pos = reply.position
                        hub.changed.notify_all()
            except (grpc.RpcError, ValueError) as exc:
                with hub.changed:
                    if self.pos != -1:
                        LOG.warning("replica unavailable %s: %s", group.stream, exc)
                    self.pos = -1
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

    def read(self, method, request, timeout):
        end = monotonic() + timeout
        with self.hub.changed:
            pos = self.hub.epoch
            ready = [
                m for m in self.members if m.pos == pos and m.model == self.hub.model
            ]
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

    def Describe(self, request, timeout):
        return self.read("Describe", request, timeout)

    def Rank(self, request, timeout):
        return self.read("Rank", request, timeout)

    def Prefix(self, request, timeout):
        return self.read("Prefix", request, timeout)


class Behind(Exception):
    pass


def members(groups):
    return [m for g in groups for m in g.members]


class Managed(Coordinator):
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
        self.readers = self.waiting_writers = 0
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
            draining = []
            if not self.readers and self.retired:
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
            metrics.CUTOVERS.inc()
            LOG.info("active generation %s", spec["generation"])

    def ready(self):
        return self.model and all(
            any(m.pos == self.epoch and m.model == self.model for m in group.members)
            for group in self.shards
        )

    def Upsert(self, doc, ctx):
        validate(ctx, doc)
        end = monotonic() + min(ctx.time_remaining(), 4)
        with self.changed:
            if not self.model:
                ctx.abort(grpc.StatusCode.UNAVAILABLE, "initializing replicas")
            self.waiting_writers += 1
            try:
                if not self.changed.wait_for(
                    lambda: not self.readers, max(0, end - monotonic())
                ):
                    ctx.abort(grpc.StatusCode.DEADLINE_EXCEEDED, "waiting for readers")
            finally:
                self.waiting_writers -= 1
                self.changed.notify_all()
            with self.db:
                cursor = self.db.execute(
                    "INSERT INTO events(id,body) VALUES(?,?)", (doc.id, doc.text)
                )
            self.epoch = cursor.lastrowid
            position = self.epoch
            self.changed.notify_all()
            while not all(
                any(m.pos >= position and m.model == self.model for m in group.members)
                for group in self.shards
            ):
                left = end - monotonic()
                if left <= 0:
                    ctx.abort(
                        grpc.StatusCode.DEADLINE_EXCEEDED,
                        "journaled, replication pending",
                    )
                self.changed.wait(left)
        return pb.Ack()

    def read(self, operation, query, ctx):
        with self.changed:
            if not self.changed.wait_for(
                lambda: not self.waiting_writers and self.ready(),
                timeout=min(2, ctx.time_remaining()),
            ):
                ctx.abort(grpc.StatusCode.UNAVAILABLE, "waiting for current replicas")
            self.readers += 1
        try:
            return operation(query, ctx)
        finally:
            with self.changed:
                self.readers -= 1
                self.changed.notify_all()

    def Find(self, q, ctx):
        return self.read(super().Find, q, ctx)

    def Suggest(self, q, ctx):
        return self.read(super().Suggest, q, ctx)

    def call(self, ctx, method, req, end, shards=None):
        try:
            return super().call(ctx, method, req, end, shards)
        except Behind:
            ctx.abort(grpc.StatusCode.UNAVAILABLE, "no current replica for a partition")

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
        self.db.close()
        self.guard.close()

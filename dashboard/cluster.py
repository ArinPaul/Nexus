"""Disposable loopback services for the interactive Nexus console."""

import json
import time
from collections import deque
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import RLock

import grpc
from prometheus_client import REGISTRY

from nexus import api_pb2 as pb
from nexus import api_pb2_grpc as rpc
from nexus import transport
from nexus.dev_certs import issue
from nexus.managed import Managed, owner
from nexus.replica import Replica
from nexus.server import serve
from nexus.snapshot import snapshot

SEED = [
    "Road trip guide • Plan a car journey along the coast with scenic stops.",
    "Vehicle maintenance • Check the engine oil and tire pressure before driving.",
    "Highway safety • A driver needs extra braking distance in rain.",
    "Electric car charging • Locate fast charging stations along your route.",
    "Bicycle workshop • Repair a puncture and replace a worn inner tube.",
    "Transport planning • Compare rail, road and bus connections.",
    "Python programming • Write a small program to parse a CSV file.",
    "Compiler design • Turn source code into instructions for a virtual machine.",
    "Software testing • Run isolated tests for every code change.",
    "Language tools • Analyze a Python program with an abstract syntax tree.",
    "Development workflow • Build and deploy software using continuous integration.",
    "Database recovery • Restore a SQLite journal after a server restart.",
    "Search engine internals • An inverted index maps words to document IDs.",
    "Ranking with BM25 • Use global document frequency to score a search query.",
    "Semantic retrieval • Match a query to documents using vector similarity.",
    "Autocomplete • A trie makes prefix search fast.",
    "Distributed indexing • Partition an index across several shards.",
    "Replica failover • Route a read to a healthy copy during an outage.",
]
QUERIES = (
    "search",
    "automobile",
    "python",
    "engine",
    "road",
    "software",
    "index",
    "retrieval",
)


class Demo(ExitStack):
    def __init__(self, vectors=False):
        super().__init__()
        self.lock = RLock()
        self.nodes = {}
        self.vectors = vectors
        self.calls = deque(maxlen=500)
        self.total = 0
        self.errors = 0
        self.generation = 0
        try:
            self.boot()
        except BaseException:
            self.close()
            raise

    def boot(self):
        self.path = Path(self.enter_context(TemporaryDirectory()))
        issue(self.path, local=True)
        self.layout = self.path / "layout.json"
        self.journal = self.path / "gateway.db"
        self.callback(self.cleanup_nodes)
        self.provision(2)
        self.hub = Managed(self.journal, self.layout, self.path / "outbound")
        self.callback(self.hub.close)
        server, port = serve(
            self.hub, "127.0.0.1:0", self.path / "gateway", writers=["writer"]
        )
        self.callback(lambda: server.stop(0).wait())
        self.clients = {
            role: rpc.SearchStub(
                self.enter_context(
                    transport.channel(f"127.0.0.1:{port}", self.path / role)
                )
            )
            for role in ("reader", "writer")
        }
        self.wait()
        for key, body in self.seed():
            self.call("Upsert", pb.Document(id=key, text=body))
        self.workload()

    def seed(self):
        return ((f"doc-{i:03}", body) for i, body in enumerate(SEED, 1))

    def wait(self):
        end = time.monotonic() + 15
        while time.monotonic() < end:
            self.hub.tick()
            with self.hub.changed:
                if self.hub.ready() and not self.hub.pending:
                    return
            time.sleep(0.025)
        raise TimeoutError("Waiting for replica synchronization")

    def start_node(self, name, address="127.0.0.1:0"):
        replica = Replica(
            self.path / (name + ".db"),
            "corpus.txt",
            "data/minilm" if self.vectors else None,
            self.vectors,
        )
        try:
            server, port = serve(replica, address, self.path / "replicas")
        except BaseException:
            replica.close()
            raise
        addr = f"127.0.0.1:{port}"
        self.nodes[addr] = (name, server, replica)
        return addr

    def stop_node(self, addr):
        name, server, replica = self.nodes[addr]
        if server:
            server.stop(0).wait()
            replica.close()
            self.nodes[addr] = (name, None, None)

    def cleanup_nodes(self):
        for addr in list(self.nodes):
            self.stop_node(addr)
            del self.nodes[addr]

    def provision(self, count):
        self.generation += 1
        groups = {
            g: [self.start_node(f"{self.generation}-{g}-{i}") for i in (1, 2)]
            for g in ("east", "west", "north")[:count]
        }
        self.layout.write_text(
            json.dumps({"generation": f"v{self.generation}", "groups": groups})
        )

    def migrate(self):
        if self.generation >= 10:
            raise ValueError("Restart the demo for more migrations")
        previous = list(self.nodes)
        self.provision(3 if len(self.hub.shards) == 2 else 2)
        self.hub.reload()
        self.wait()
        self.hub.tick()
        for addr in previous:
            self.stop_node(addr)
            del self.nodes[addr]

    def call(self, method, msg, role=None):
        role = role or ("writer" if method == "Upsert" else "reader")
        status = "OK"
        start = time.perf_counter()
        try:
            return getattr(self.clients[role], method)(msg, timeout=5)
        except grpc.RpcError as exc:
            self.errors += 1
            status = exc.code().name
            raise
        finally:
            self.total += 1
            self.calls.append(
                {
                    "n": self.total,
                    "method": method,
                    "role": role,
                    "status": status,
                    "query": msg.id if method == "Upsert" else msg.text,
                    "ms": round(1000 * (time.perf_counter() - start), 3),
                    "time": time.strftime("%H:%M:%S"),
                }
            )

    def workload(self):
        start = time.perf_counter()
        for i in range(48):
            term = QUERIES[i % len(QUERIES)]
            if i % 5 == 0:
                self.call("Suggest", pb.Query(text=term[:2], k=5))
            else:
                self.call(
                    "Find",
                    pb.Query(text=term, k=5, semantic_weight=0.6 if i % 3 else 0),
                )
        self.rate = 48 / (time.perf_counter() - start)

    def state(self):
        self.hub.tick()
        with self.hub.changed:
            docs = dict(self.hub.db.execute("SELECT id,body FROM events ORDER BY seq"))
            groups = [g.name for g in self.hub.shards]
            replicas = [
                {
                    "group": g.name,
                    "slot": i + 1,
                    "position": m.pos,
                    "online": self.nodes[m.address][1] is not None,
                    "current": m.pos == self.hub.epoch and m.model == self.hub.model,
                }
                for g in self.hub.shards
                for i, m in enumerate(g.members)
            ]
            return {
                "docs": [
                    {"id": k, "text": v, "group": owner(k, groups)}
                    for k, v in docs.items()
                ],
                "replicas": replicas,
                "epoch": self.hub.epoch,
                "ready": bool(self.hub.ready()),
                "generation": self.hub.spec["generation"],
                "calls": list(self.calls),
                "total": self.total,
                "errors": self.errors,
                "rate": self.rate,
                "model": "MiniLM + HNSW" if self.vectors else "LSA",
                "counters": {
                    name: REGISTRY.get_sample_value("nexus_" + name + "_total")
                    for name in ("failovers", "cutovers", "retries")
                },
            }

    def action(self, op, body):
        with self.lock:
            if op == "state":
                return self.state()
            if op == "workload":
                self.workload()
            elif op == "migrate":
                self.migrate()
            elif op == "toggle":
                group = next(
                    (g for g in self.hub.shards if g.name == body.get("group")), None
                )
                if not group:
                    raise ValueError("Unknown shard")
                addr = group.members[0].address
                name, server, _ = self.nodes[addr]
                if server:
                    self.stop_node(addr)
                else:
                    self.start_node(name, addr)
            elif op == "snapshot":
                dest = self.path / "export.db"
                dest.unlink(missing_ok=True)
                snapshot(self.journal, dest)
                return dest.read_bytes()
            elif op == "permission":
                try:
                    self.call(
                        "Upsert",
                        pb.Document(id="permission-check", text="restricted"),
                        "reader",
                    )
                except grpc.RpcError as exc:
                    if exc.code() == grpc.StatusCode.PERMISSION_DENIED:
                        return {"message": "Reader write blocked · PERMISSION_DENIED"}
                    raise
                raise RuntimeError("Unexpected reader access")
            elif op == "put":
                if (
                    not isinstance(body.get("id"), str)
                    or not isinstance(body.get("text"), str)
                    or not body["text"].strip()
                ):
                    raise ValueError("Provide an ID and document text")
                self.call("Upsert", pb.Document(id=body["id"], text=body["text"]))
            elif op in ("search", "suggest"):
                if not isinstance(body.get("text"), str) or not body["text"].strip():
                    raise ValueError("Enter a query")
                q = pb.Query(
                    text=body["text"],
                    k=int(body.get("k", 5)),
                    semantic_weight=float(body.get("weight", 0)),
                )
                if op == "suggest":
                    return {"terms": list(self.call("Suggest", q).terms)}
                hits = self.call("Find", q).hits
                return {
                    "hits": [
                        {
                            "id": h.id,
                            "score": h.score,
                            "bm25": h.bm25,
                            "cosine": h.cosine,
                        }
                        for h in hits
                    ],
                    "ms": self.calls[-1]["ms"],
                }
            else:
                raise ValueError("Unknown action")
            return {}

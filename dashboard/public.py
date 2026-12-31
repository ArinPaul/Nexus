"""Read-only public visitor API. The local admin HTTP handler is never mounted."""

import json
import sysconfig
from collections import deque
from http import HTTPStatus
from pathlib import Path
from threading import Lock
from time import monotonic
from types import SimpleNamespace

import grpc
import numpy as np

from dashboard.cluster import Demo
from nexus import api_pb2 as pb
from nexus.index import Index, prepare
from nexus.managed import owner

ROOT = Path(__file__).parent


class PublicDemo(Demo):
    def seed(self):
        self.collection = json.loads(Path("data/docs.json").read_text())
        vectors = np.load("data/vectors.npy", allow_pickle=False)
        lookup = dict(zip(self.collection.values(), vectors, strict=True))
        for _, _, replica in self.nodes.values():
            # Search still encodes new queries online. Only immutable seed texts
            # use precomputed document vectors from the same pinned model.
            model = replica.index.model
            self.encoder = model
            replica.index.model = SimpleNamespace(
                version=model.version, encode_text=lookup.__getitem__, query=model.query
            )
        return self.collection.items()

    def call(self, method, msg, role=None):
        try:
            return super().call(method, msg, role)
        finally:
            self.calls[-1]["query"] = "Hidden"

    def state(self):
        data = super().state()
        data.pop("docs")
        data["calls"] = data["calls"][-48:]
        data["public"] = True
        return data

    def preview(self, body):
        text = body.get("document")
        query = body.get("text")
        if (
            not isinstance(text, str)
            or not 1 <= len(text) <= 1500
            or not isinstance(query, str)
            or not 1 <= len(query) <= 128
        ):
            raise ValueError("Enter a document and a query")
        index = Index(self.encoder)
        index.put("preview", prepare(text), text)
        hits = index.rank(
            pb.Query(text=query, k=1, semantic_weight=0.6), index.stats(query)
        )
        return {
            "score": hits[0].score if hits else 0,
            "bm25": hits[0].bm25 if hits else 0,
            "cosine": hits[0].cosine if hits else 0,
        }


class Limit:
    """Process-wide sliding window, independent of proxy or visitor headers."""

    def __init__(self, count, seconds):
        self.times = deque()
        self.count = count
        self.seconds = seconds
        self.lock = Lock()

    def allow(self):
        with self.lock:
            now = monotonic()
            while self.times and self.times[0] <= now - self.seconds:
                self.times.popleft()
            if len(self.times) >= self.count:
                return False
            self.times.append(now)
            return True


class Application:
    def __init__(self, demo):
        self.demo = demo
        self.limits = {
            "workload": Limit(1, 15),
            "preview": Limit(3, 1),
            "state": Limit(40, 1),
            "search": Limit(12, 1),
            "suggest": Limit(24, 1),
        }
        self.assets = {
            "/trace": ("application/json", Path("data/trace.json").read_bytes()),
            "/": ("text/html", (ROOT / "index.html").read_bytes()),
            "/app.js": ("text/javascript", (ROOT / "app.js").read_bytes()),
            "/style.css": ("text/css", (ROOT / "style.css").read_bytes()),
            "/benchmarks": (
                "application/json",
                json.dumps(
                    {
                        n: json.loads(Path(f"benchmarks/{n}.json").read_text())
                        for n in (
                            "ann",
                            "ann-ef96",
                            "replicated-load",
                            "snapshot-load",
                            "quality",
                        )
                    }
                ).encode(),
            ),
            "/python-license": (
                "text/plain",
                (Path(sysconfig.get_path("stdlib")) / "LICENSE.txt").read_bytes(),
            ),
        }
        groups = tuple(demo.hub.spec["groups"])
        self.assets["/catalog"] = (
            "application/json",
            json.dumps(
                [
                    {"id": key, "text": body, "group": owner(key, groups)}
                    for key, body in demo.collection.items()
                ]
            ).encode(),
        )

    def __call__(self, env, start_response):
        def send(data, code=200, mime="application/json"):
            if not isinstance(data, bytes):
                data = json.dumps(data, allow_nan=False).encode()
            start_response(
                f"{code} {HTTPStatus(code).phrase}",
                [
                    ("Content-Type", mime + "; charset=utf-8"),
                    ("Content-Length", str(len(data))),
                    ("Cache-Control", "no-store"),
                    ("X-Content-Type-Options", "nosniff"),
                    ("Referrer-Policy", "no-referrer"),
                    (
                        "Content-Security-Policy",
                        "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; frame-ancestors 'self' https://huggingface.co; base-uri 'none'; form-action 'self'",
                    ),
                ],
            )
            return [data]

        path = env["PATH_INFO"]
        if env["REQUEST_METHOD"] in ("GET", "HEAD"):
            if path == "/healthz":
                with self.demo.hub.changed:
                    ready = bool(self.demo.hub.ready())
                return send({"ready": ready}, 200 if ready else 503)
            if path in self.assets:
                mime, data = self.assets[path]
                return send(data, mime=mime)
        op = path.removeprefix("/api/")
        if (
            env["REQUEST_METHOD"] != "POST"
            or not path.startswith("/api/")
            or op not in self.limits
        ):
            return send({"error": "Unavailable in the public demo"}, 404)
        if env.get("CONTENT_TYPE") != "application/json":
            return send({"error": "Use JSON"}, 415)
        if not self.limits[op].allow():
            return send({"error": "Demo is busy. Please try again shortly."}, 429)
        try:
            length = int(env.get("CONTENT_LENGTH") or 0)
            if not 0 < length <= 8192:
                return send({"error": "Request too large or empty"}, 413)
            body = json.loads(env["wsgi.input"].read(length))
            if not isinstance(body, dict):
                raise TypeError
            if op in ("suggest", "search") and (
                not isinstance(body.get("text"), str)
                or len(body["text"]) > 256
                or not 1 <= int(body.get("k", 5)) <= 20
            ):
                raise ValueError
            with self.demo.lock:
                if op == "preview":
                    return send(self.demo.preview(body))
                return send(self.demo.action(op, body))
        except (RecursionError, ValueError, TypeError, OverflowError):
            return send(
                {"error": "Check the input length, terms, and result count (1–20)."},
                400,
            )
        except grpc.RpcError as exc:
            if exc.code() == grpc.StatusCode.INVALID_ARGUMENT:
                return send(
                    {"error": "Enter valid words and a weight between 0 and 1."}, 400
                )
            return send({"error": "The cluster is catching up. Retry shortly."}, 503)


def main():
    from waitress import serve

    with PublicDemo(vectors=True) as demo:
        print("Nexus ready on port 7860", flush=True)
        serve(
            Application(demo),
            host="0.0.0.0",
            port=7860,
            threads=4,
            connection_limit=64,
            max_request_body_size=8192,
            channel_timeout=30,
            expose_tracebacks=False,
        )


if __name__ == "__main__":
    main()

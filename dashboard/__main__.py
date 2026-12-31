"""Local-only HTTP bridge for the interactive demo."""

import argparse
import json
import signal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import grpc
from prometheus_client import generate_latest

from dashboard.cluster import Demo

ROOT = Path(__file__).parent
FILES = {
    "/": ("index.html", "text/html"),
    "/app.js": ("app.js", "text/javascript"),
    "/style.css": ("style.css", "text/css"),
}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def allowed(self):
        port = self.server.server_port
        host = self.headers.get("Host")
        return (
            host in (f"127.0.0.1:{port}", f"localhost:{port}")
            and self.headers.get("Origin", "http://" + host) == "http://" + host
        )

    def send(self, data, kind="application/json", code=200):
        if not isinstance(data, bytes):
            data = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'",
        )
        if kind == "application/octet-stream":
            self.send_header(
                "Content-Disposition", 'attachment; filename="nexus-demo.db"'
            )
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not self.allowed():
            return self.send_error(403)
        if self.path in FILES:
            file, kind = FILES[self.path]
            return self.send((ROOT / file).read_bytes(), kind + "; charset=utf-8")
        if self.path == "/metrics":
            return self.send(generate_latest(), "text/plain; charset=utf-8")
        if self.path == "/benchmarks":
            return self.send(
                {
                    f: json.loads(Path(f"benchmarks/{f}.json").read_text())
                    for f in (
                        "replicated-load",
                        "snapshot-load",
                        "quality",
                        "ann",
                        "ann-ef96",
                    )
                }
            )
        self.send_error(404)

    def do_POST(self):
        if (
            not self.allowed()
            or self.headers.get("Content-Type") != "application/json"
            or not self.path.startswith("/api/")
        ):
            return self.send_error(403)
        try:
            length = int(self.headers.get("Content-Length", 0))
            if not 0 < length <= 400000:
                raise ValueError("Invalid request size")
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise TypeError("Expected an object")
            result = self.server.demo.action(self.path[5:], body)
            self.send(
                result,
                "application/octet-stream"
                if isinstance(result, bytes)
                else "application/json",
            )
        except grpc.RpcError as exc:
            self.send({"error": exc.details() or exc.code().name}, code=400)
        except (TypeError, ValueError, OverflowError, TimeoutError) as exc:
            self.send({"error": str(exc)}, code=400)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8791)
    parser.add_argument("--vectors", action="store_true")
    args = parser.parse_args()
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        with (
            ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server,
            Demo(args.vectors) as demo,
        ):
            server.demo = demo
            print(
                f"Nexus dashboard · http://127.0.0.1:{server.server_port}", flush=True
            )
            server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()

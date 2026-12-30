"""Shared integration fixtures for isolated SQLite shards and test-only TLS identities."""

import subprocess
from contextlib import contextmanager

import grpc

from nexus import api_pb2_grpc as rpc
from nexus.server import Coordinator, Shard, serve


@contextmanager
def cluster(path):
    running = []

    def start(service):
        server, port = serve(service, "127.0.0.1:0")
        running.append((server, service))
        return f"127.0.0.1:{port}"

    try:
        targets = [start(Shard(path / f"{i}.db", "corpus.txt")) for i in range(2)]
        with grpc.insecure_channel(start(Coordinator(targets))) as channel:
            yield rpc.SearchStub(channel), running
    finally:
        for server, service in reversed(running):
            server.stop(0).wait()
            service.close()


def identity(folder, name):
    path = folder / name
    path.mkdir(mode=0o700)
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            f"/CN={name}",
            "-addext",
            "subjectAltName=IP:127.0.0.1",
            "-keyout",
            str(path / "key.pem"),
            "-out",
            str(path / "cert.pem"),
        ],
        check=True,
        stderr=subprocess.PIPE,
    )
    return path


def pair(folder, left, right):
    a = identity(folder, left)
    b = identity(folder, right)
    for local, remote in ((a, b), (b, a)):
        (local / "trust.pem").write_bytes((remote / "cert.pem").read_bytes())
    return a, b

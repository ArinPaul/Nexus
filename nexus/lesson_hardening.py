"""Test both mTLS hops and simulate a change in shard membership."""

import hashlib
import subprocess
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory

import grpc

from nexus import api_pb2 as pb
from nexus import api_pb2_grpc as rpc
from nexus import transport
from nexus.bench import start
from nexus.server import route


def placement(key, members):
    def score(member):
        payload = f"{key}\0{member}".encode()
        return hashlib.blake2b(payload, digest_size=16).digest()

    return sorted(members, key=score, reverse=True)


def migration(count=10000):
    old = ("east", "west", "north")
    new = (*old, "south")
    modulo = rendezvous = 0
    for i in range(count):
        key = str(i)
        modulo += route(key, len(old)) != route(key, len(new))
        rendezvous += placement(key, old)[0] != placement(key, new)[0]
    return modulo, rendezvous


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


def exercise(folder):
    client, gateway = pair(folder, "client", "gateway")
    outbound, shard = pair(folder, "outbound", "shard")
    with ExitStack() as stack:
        worker = start(stack, "--db", str(folder / "index.db"), "--tls-dir", str(shard))
        target = start(
            stack,
            "--shards",
            worker,
            "--tls-dir",
            str(gateway),
            "--shard-tls-dir",
            str(outbound),
        )
        with transport.channel(target, client) as channel:
            public = rpc.SearchStub(channel)
            public.Upsert(pb.Document(id="demo", text="car road"), timeout=4)
            query = pb.Query(text="car", k=1)
            hits = public.Find(query, timeout=4).hits
            if [hit.id for hit in hits] != ["demo"]:
                raise AssertionError("Unexpected search result")
            print("Client -> coordinator -> shard: demo")

        # Trust the genuine shard server but present the public client's identity.
        (client / "trust.pem").write_bytes((shard / "cert.pem").read_bytes())
        with transport.channel(worker, client) as channel:
            try:
                rpc.PartitionStub(channel).Describe(query, timeout=4)
            except grpc.RpcError as exc:
                if exc.code() != grpc.StatusCode.UNAVAILABLE:
                    raise
                print("Public client -> shard: UNAVAILABLE")
            else:
                raise AssertionError("Shard accepted the public client")
        with transport.channel(worker, outbound) as channel:
            stats = rpc.PartitionStub(channel).Describe(query, timeout=4)
            if stats.count != 1:
                raise AssertionError("Expected one document")
            print("Coordinator identity -> shard: 1 document")


def main():
    modulo, rendezvous = migration()
    print(f"Moved out of 10000: modulo={modulo}, rendezvous={rendezvous}")
    with TemporaryDirectory() as folder:
        exercise(Path(folder))


if __name__ == "__main__":
    main()

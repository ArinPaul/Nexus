# Lesson 9 · Hardening service connections and planning shard changes

This lesson adds optional mutual TLS to the actual gRPC client and server. It also simulates a different shard placement strategy offline. Keep your existing shard order and data. Nothing in the simulation changes the live route function.

## 1. Run a private experiment

Use Python 3.13 and the OpenSSL command with support for req -addext. The program creates one-day development identities in a temporary directory and starts separate coordinator and shard processes on loopback. Only the temporary test database is written.

```sh
.venv/bin/python -m nexus.lesson_hardening
.venv/bin/python -m pytest -q tests/test_lesson_hardening.py
```

### Recorded output

```text
Moved out of 10000: modulo=7492, rendezvous=2555
Client -> coordinator -> shard: demo
Public client -> shard: UNAVAILABLE
Coordinator identity -> shard: 1 document
```

A certificate verification failure may also appear on standard error. The exercise deliberately presents the wrong identity to the shard. The final successful call checks that the shard is still reachable. UNAVAILABLE alone does not diagnose a certificate problem.

## 2. Separate the two connections

```text
Search client ── mutual TLS ──► coordinator listener
                                coordinator outbound identity ── mutual TLS ──► shard
Search client ── wrong client identity ──► rejected at the shard
```

Each endpoint has its own directory. The client trusts the gateway, while the gateway accepts the client. The coordinator uses a separate outbound identity trusted by the shard. Giving a public client the same trusted issuer as the internal caller would defeat this separation. This lab uses separate self-signed certificates and temporary unencrypted private keys in private directories. Use managed identities and separate trust policies for a real environment.

| File | Contents |
|---|---|
| cert.pem | This endpoint's certificate chain |
| key.pem | Private key for this endpoint |
| trust.pem | Certificates trusted for the opposite endpoint |

The shared logic is in [transport.py](nexus/transport.py).

```python
"""Optional mutual TLS for a gRPC client or listener."""

from pathlib import Path

import grpc


def credentials(directory):
    folder = Path(directory)
    return tuple(
        (folder / name).read_bytes() for name in ("trust.pem", "key.pem", "cert.pem")
    )


def channel(target, directory=None):
    if directory is None:
        return grpc.insecure_channel(target)
    roots, key, cert = credentials(directory)
    return grpc.secure_channel(target, grpc.ssl_channel_credentials(roots, key, cert))


def listen(server, address, directory=None):
    if directory is None:
        return server.add_insecure_port(address)
    roots, key, cert = credentials(directory)
    identity = grpc.ssl_server_credentials(
        [(key, cert)], root_certificates=roots, require_client_auth=True
    )
    return server.add_secure_port(address, identity)
```

credentials reads bytes in the order expected by the channel helper. With a directory supplied, the client uses a secure channel. The listener requires the peer to present a trusted client certificate. A missing credential raises an error without switching to plaintext. The only plaintext path is an omitted directory. The default development launcher and Compose configuration still omit these options.

## 3. Follow the CLI wiring

These are the changed lines and surrounding context in [client.py](nexus/client.py) and [server.py](nexus/server.py). Both modules import transport. The coordinator must be given both TLS directories together or neither.

```python
def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", default="127.0.0.1:50051")
    parser.add_argument("--tls-dir", help="client identity and trusted server roots")
    commands = parser.add_subparsers(required=True, dest="action")
    put = commands.add_parser("put")
    put.add_argument("id")
    put.add_argument("text")
    for name in ("find", "suggest"):
        cmd = commands.add_parser(name)
        cmd.add_argument("text")
        cmd.add_argument("-k", type=int, default=10)
        if name == "find":
            cmd.add_argument("--weight", type=float, default=0)
    args = parser.parse_args()
    with transport.channel(args.target, args.tls_dir) as ch:
        stub = rpc.SearchStub(ch)
```

```python
class Coordinator(rpc.SearchServicer):
    def __init__(self, targets, shard_tls_dir=None):
        if len(set(targets)) != len(targets):
            raise ValueError("duplicate shard address")
        self.channels = [transport.channel(t, shard_tls_dir) for t in targets]
        self.shards = [rpc.PartitionStub(ch) for ch in self.channels]
        self.pool = ThreadPoolExecutor(max_workers=32)
        self.write_lock = threading.Lock()
        self.epoch = 0
```

```python
def serve(service, address, tls_dir=None):
    server = grpc.server(
        ThreadPoolExecutor(max_workers=16),
        maximum_concurrent_rpcs=64,
        options=[("grpc.so_reuseport", 0)],
    )
    if isinstance(service, Shard):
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
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--db")
    mode.add_argument("--shards", nargs="+")
    args = parser.parse_args()
    if args.db and args.shard_tls_dir is not None:
        parser.error("--shard-tls-dir applies only to the coordinator")
    if args.shards and (args.tls_dir is None) != (args.shard_tls_dir is None):
        parser.error("provide both TLS directories or neither for the coordinator")
    service = (
        Shard(args.db, args.corpus)
        if args.db
        else Coordinator(args.shards, args.shard_tls_dir)
    )
    server, port = serve(service, args.listen, args.tls_dir)
    print(type(service).__name__, "listening on", port, flush=True)
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    stop.wait()
    server.stop(4).wait()
    service.close()


if __name__ == "__main__":
    main()
```

For a deployment with pre-provisioned credentials, use the following templates in separate terminals. Replace the paths with real, mounted directories. The example assumes the server certificates cover 127.0.0.1. The automatic lesson above provisions its own temporary identities and does not leave these directories behind.

```sh
.venv/bin/python -m nexus.server --listen 127.0.0.1:51052 --db shard.db --tls-dir /run/nexus/shard
.venv/bin/python -m nexus.server --listen 127.0.0.1:51051 --shards 127.0.0.1:51052 --tls-dir /run/nexus/gateway --shard-tls-dir /run/nexus/outbound
.venv/bin/python -m nexus.client --target 127.0.0.1:51051 --tls-dir /run/nexus/client put demo "car road"
.venv/bin/python -m nexus.client --target 127.0.0.1:51051 --tls-dir /run/nexus/client find car
```

## 4. Simulate a membership change

[Lesson 5](LESSON_05.md) showed why changing the shard count can strand data. Rendezvous hashing, also called highest random weight hashing, scores each document ID against each stable shard name and assigns it to the highest score. Adding a shard preserves every old score, so only keys won by the newcomer move. For 10,000 sequential IDs and three original members, this run moved 74.92% with modulo and 25.55% with rendezvous. Those are observed fractions for this exact input.

This implementation sorts every candidate to expose the full preference order. That costs O(S log S) comparisons for S members. If only the owner is needed, max takes O(S). The second name is a possible replica location, but no replica data is created. A live migration needs routing versions, backfill, verification, a coordinated cutover and a rollback plan.

## Walk through the [complete program](nexus/lesson_hardening.py)

**Line 1**  Reuse the real process launcher, transport configuration, public Search stub, internal Partition stub and current modulo routing function.

```python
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
```

**Line 18**  For each named member, hash the document ID, a separator and the member name. Sort by descending digest bytes. Existing members keep their scores when the new member appears.

```python
def placement(key, members):
    def score(member):
        payload = f"{key}\0{member}".encode()
        return hashlib.blake2b(payload, digest_size=16).digest()

    return sorted(members, key=score, reverse=True)
```

**Line 26**  Compare the owners with three and four members for the same keys. Adding a Boolean increments the counter only when the chosen owner changed.

```python
def migration(count=10000):
    old = ("east", "west", "north")
    new = (*old, "south")
    modulo = rendezvous = 0
    for i in range(count):
        key = str(i)
        modulo += route(key, len(old)) != route(key, len(new))
        rendezvous += placement(key, old)[0] != placement(key, new)[0]
    return modulo, rendezvous
```

**Line 37**  Create a private directory. OpenSSL generates a temporary key and self-signed certificate with a loopback IP subject alternative name. The command uses argument lists and fails on nonzero exit. The private key is never copied into the opposite endpoint.

```python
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
```

**Line 65**  Create two identities, then place the other endpoint's public certificate in each trust file.

```python
def pair(folder, left, right):
    a = identity(folder, left)
    b = identity(folder, right)
    for local, remote in ((a, b), (b, a)):
        (local / "trust.pem").write_bytes((remote / "cert.pem").read_bytes())
    return a, b
```

**Line 73**  Build two trust pairs. Start a real shard and coordinator with TLS options. Write one document via the public API, search for it and verify its exact ID.

```python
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
```

**Line 96**  For a controlled negative test, change only the temporary client's trusted server certificate. It trusts the real shard but still presents its own public identity. Require rejection, then check the same shard with the coordinator's outbound identity. ExitStack closes the temporary servers.

```python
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
```

**Line 114**  Run the placement simulation first. Use TemporaryDirectory for the TLS exercise so the database and ephemeral credentials are removed after the servers close.

```python
def main():
    modulo, rendezvous = migration()
    print(f"Moved out of 10000: modulo={modulo}, rendezvous={rendezvous}")
    with TemporaryDirectory() as folder:
        exercise(Path(folder))


if __name__ == "__main__":
    main()
```

## Read the [tests](tests/test_lesson_hardening.py)

The first test checks that adding a node preserves the ordering of existing members. The remaining tests cover missing credentials, an incomplete coordinator configuration, successful two-hop search and a rejected direct RPC.

```python
import subprocess
import sys

import pytest

from nexus import transport
from nexus.lesson_hardening import exercise, migration, placement


def test_rendezvous_placement():
    old = ("east", "west", "north")
    for i in range(500):
        key = str(i)
        ranking = placement(key, old)
        assert ranking == placement(key, reversed(old))
        expanded = placement(key, (*old, "south"))
        assert [node for node in expanded if node != "south"] == ranking
    modulo, rendezvous = migration()
    assert 0 < rendezvous < modulo


def test_missing_credentials_do_not_fall_back(tmp_path):
    with pytest.raises(FileNotFoundError):
        transport.channel("127.0.0.1:1", tmp_path)


def test_coordinator_refuses_incomplete_tls_config():
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "nexus.server",
            "--listen",
            "127.0.0.1:0",
            "--shards",
            "127.0.0.1:1",
            "--tls-dir",
            "inbound",
        ],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 2
    assert "both TLS directories" in result.stderr


def test_separate_trust_domains(tmp_path, capsys):
    exercise(tmp_path)
    output = capsys.readouterr().out
    assert "coordinator -> shard: demo" in output
    assert "Public client -> shard: UNAVAILABLE" in output
    assert "Coordinator identity -> shard: 1 document" in output
```

## 5. Check the deployment boundary

This smoke test runs a disposable cluster inside one container, with only loopback available. It tests the image's search path. The separate host exercise above tests mTLS.

```sh
docker compose config --quiet
docker build -t nexus-search:lesson9 .
docker run --rm --network none --entrypoint python nexus-search:lesson9 -B -m nexus.lesson_sharding apple -k 1
```

A production launch still needs authenticated role-level permissions, managed certificate rotation, traffic limits, monitoring, backups with coordinated restore tests, replicated data and tested failover. This exercise leaves the existing deployment and its data untouched.

# Lesson 13 · Deploy, authorize requests and monitor the cluster

## 1. Run an isolated stack

The original compose.yaml is still the small development cluster. This separate project uses two groups, two replicas per group, a journal gateway, optional monitoring and short-lived CLI containers. Run from the repository root with Docker Desktop running. The first command downloads the pinned weights if needed. The build enables optional dependencies. The model is mounted read-only at runtime. The monitoring profile pulls the Prometheus and Grafana images.

```sh
.venv/bin/python -m nexus.vectors
docker build --build-arg VECTORS=1 -t nexus-search:managed .
docker compose -f compose.managed.yaml --profile monitoring config --quiet
docker compose -f compose.managed.yaml --profile monitoring up -d --wait --wait-timeout 120
docker compose -f compose.managed.yaml --profile monitoring ps
```

The first startup creates credential volumes and four SQLite files plus a gateway journal. The bootstrap container should exit with status 0. Give the replicas time to verify their model files and initialize. The gateway health check reads its readiness gauge.

## 2. Exercise both roles

The first command inserts synthetic text. The reader should retrieve travel for a query without an exact word match. The third command deliberately tests denial and should exit with PERMISSION_DENIED.

```sh
docker compose -f compose.managed.yaml run --rm --no-deps writer put travel "bicycle puncture repair"
docker compose -f compose.managed.yaml run --rm --no-deps reader find "flat tire" --weight 0.6
docker compose -f compose.managed.yaml run --rm --no-deps reader put blocked "should fail"
```

The recorded cosine value for travel was 0.231010 and the hybrid score was 0.138606. The reader can call Find and Suggest. With --writer-cn writer only a peer whose verified certificate has that common name can call Upsert. Both hops require mutual TLS in this Compose file. Run both identities on a trusted test host. A person with access to Docker can launch the writer container too.

## 3. Inspect the deployment files

### [Dockerfile](Dockerfile)

**Line 1**  VECTORS=1 installs the optional libraries and verifies imports in the Linux image. Build the schema, prepare the writable data directory, then run the service under UID 10001.

```dockerfile
FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
ARG VECTORS=0
COPY requirements-vector.txt .
RUN if [ "$VECTORS" = "1" ]; then pip install --no-cache-dir -r requirements-vector.txt && python -c 'import faiss, onnxruntime, tokenizers'; fi
COPY nexus nexus
COPY corpus.txt .
RUN python -m grpc_tools.protoc -I. --python_out=. --grpc_python_out=. nexus/api.proto \
    && mkdir /data && chown 10001:10001 /data
USER 10001:10001
ENTRYPOINT ["python", "-B", "-m", "nexus.server", "--listen", "0.0.0.0:50051"]
```

### [requirements-vector.txt](requirements-vector.txt)

**Line 1**  These are optional CPU dependencies. The default requirements add prometheus-client. The Docker ignore file allows this dependency list while excluding model files and the Python environment.

```text
faiss-cpu==1.16.1
onnxruntime==1.32.0
tokenizers==1.0.1
```

### [compose.managed.yaml](compose.managed.yaml)

**Line 1**  YAML anchors reuse image, container restrictions, model and CLI arguments. Only the certificate bootstrap runs as root. The service and tool containers use the image's unprivileged account.

```yaml
name: nexus-managed
x-service: &service
  image: nexus-search:managed
  depends_on:
    certs: {condition: service_completed_successfully}
  restart: on-failure:3
  security_opt: ["no-new-privileges:true"]
  cap_drop: ["ALL"]
  read_only: true
  tmpfs: [/tmp]
x-replica: &replica
  <<: *service
  command: ["--replica", "/data/index.db", "--tls-dir", "/tls", "--metrics", "0.0.0.0:9100", "--ann", "--model-dir", "/model"]
  environment: {OMP_NUM_THREADS: "1"}
x-client: &client
  image: nexus-search:managed
  profiles: [tools]
  entrypoint: ["python", "-B", "-m", "nexus.client", "--target", "gateway:50051", "--tls-dir", "/tls"]
```

**Line 19**  The network-isolated bootstrap writes separate identity volumes. Each replica mounts its own data volume. The four replicas share an internal service identity for the local exercise.

```yaml
services:
  certs:
    image: nexus-search:managed
    user: "0:0"
    network_mode: none
    entrypoint: ["python", "-B", "-m", "nexus.dev_certs"]
    volumes:
      - gateway-id:/identities/gateway
      - outbound-id:/identities/outbound
      - replica-id:/identities/replicas
      - writer-id:/identities/writer
      - reader-id:/identities/reader
  east1:
    <<: *replica
    volumes: ["east1:/data", "replica-id:/tls:ro", "./data/minilm:/model:ro"]
  east2:
    <<: *replica
    volumes: ["east2:/data", "replica-id:/tls:ro", "./data/minilm:/model:ro"]
  west1:
    <<: *replica
    volumes: ["west1:/data", "replica-id:/tls:ro", "./data/minilm:/model:ro"]
  west2:
    <<: *replica
    volumes: ["west2:/data", "replica-id:/tls:ro", "./data/minilm:/model:ro"]
```

**Line 43**  Configure the single writer, two sets of credentials, writer common name, token bucket and health check. Only loopback ports are published on the host. The two CLI roles mount different credentials.

```yaml
  gateway:
    <<: *service
    command: ["--journal", "/data/gateway.db", "--topology", "/config/layout.json",
              "--tls-dir", "/in", "--shard-tls-dir", "/out", "--writer-cn", "writer",
              "--qps", "500", "--metrics", "0.0.0.0:9100"]
    volumes: ["journal:/data", "gateway-id:/in:ro", "outbound-id:/out:ro", "./deploy:/config:ro"]
    ports: ["127.0.0.1:51051:50051", "127.0.0.1:19100:9100"]
    healthcheck:
      test: ["CMD", "python", "-c", "from urllib.request import urlopen; assert b'nexus_ready 1.0' in urlopen('http://localhost:9100/metrics',timeout=2).read()"]
      interval: 5s
      timeout: 4s
      retries: 12
  writer:
    <<: *client
    volumes: ["writer-id:/tls:ro"]
  reader:
    <<: *client
    volumes: ["reader-id:/tls:ro"]
```

**Line 61**  The optional monitoring profile binds Prometheus on 19090 and Grafana on 13000. The provisioned viewer is anonymous. Use this profile on a trusted development machine only. Named service data volumes persist across normal shutdowns.

```yaml
  grafana:
    profiles: [monitoring]
    image: grafana/grafana:12.3.1
    depends_on: [prometheus]
    environment:
      GF_AUTH_ANONYMOUS_ENABLED: "true"
      GF_AUTH_ANONYMOUS_ORG_ROLE: Viewer
      GF_AUTH_DISABLE_LOGIN_FORM: "true"
      GF_SECURITY_DISABLE_INITIAL_ADMIN_CREATION: "true"
      GF_ANALYTICS_REPORTING_ENABLED: "false"
      GF_ANALYTICS_CHECK_FOR_UPDATES: "false"
    volumes: ["./deploy/grafana:/etc/grafana/provisioning:ro", "./deploy/panels:/var/lib/nexus-panels:ro"]
    ports: ["127.0.0.1:13000:3000"]
  prometheus:
    profiles: [monitoring]
    image: prom/prometheus:v3.5.0
    volumes: ["./deploy/prometheus.yml:/etc/prometheus/prometheus.yml:ro", "./deploy/alerts.yml:/etc/prometheus/alerts.yml:ro"]
    ports: ["127.0.0.1:19090:9090"]
volumes:
  east1:
  east2:
  west1:
  west2:
  journal:
  gateway-id:
  outbound-id:
  replica-id:
  writer-id:
  reader-id:
```

### [deploy/layout.json](deploy/layout.json)

**Line 1**  Each stable name maps to its preferred address followed by a second independently stored copy.

```json
{
  "generation": "blue",
  "groups": {
    "east": ["east1:50051", "east2:50051"],
    "west": ["west1:50051", "west2:50051"]
  }
}
```

## 4. Understand test credentials

The init process uses OpenSSL inside the container. It creates 30-day self-signed test certificates, explicit opposite-peer trust files and owner-restricted private keys. It reuses a complete set and refuses a partial set. There is no automatic renewal. Use a managed issuer, distinct workload credentials, renewal and access controls for real infrastructure. Never publish the credentials. The gateway and replication endpoints on legacy native launch paths still need the explicit TLS flags described in Lesson 9.

### [nexus/dev_certs.py](nexus/dev_certs.py)

**Line 1**  Inspect all expected paths. On a second Compose start, leave the existing identities intact.

```python
"""Bootstrap private Docker demo volumes. Never overwrite existing credentials."""

import os
import subprocess
from pathlib import Path

ROLES = ("gateway", "outbound", "replicas", "writer", "reader")


def issue(base):
    dirs = {role: base / role for role in ROLES}
    expected = [
        folder / name
        for folder in dirs.values()
        for name in ("key.pem", "cert.pem", "trust.pem")
    ]
    if all(path.is_file() for path in expected):
        return
    if any(path.exists() for path in expected):
        raise RuntimeError("partial certificate set, refusing to overwrite it")
```

**Line 21**  Set restrictive creation permissions. Issue loopback and DNS names matching target addresses. These identities are for the example layout only.

```python
    os.umask(0o077)
    for role, folder in dirs.items():
        folder.mkdir(exist_ok=True, parents=True)
        sans = "DNS:gateway,IP:127.0.0.1"
        if role == "replicas":
            sans = ",".join(
                "DNS:" + name for name in ("east1", "east2", "west1", "west2")
            )
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-days",
                "30",
                "-subj",
                f"/CN={role}",
                "-addext",
                "subjectAltName=" + sans,
                "-keyout",
                str(folder / "key.pem"),
                "-out",
                str(folder / "cert.pem"),
            ],
            check=True,
            stderr=subprocess.PIPE,
        )
```

**Line 51**  Create each trust bundle by concatenating only public certificates. Change ownership to match the image account before the application starts.

```python
    for role, peers in {
        "gateway": ["writer", "reader"],
        "writer": ["gateway"],
        "reader": ["gateway"],
        "outbound": ["replicas"],
        "replicas": ["outbound"],
    }.items():
        folder = dirs[role]
        (folder / "trust.pem").write_bytes(
            b"".join((dirs[peer] / "cert.pem").read_bytes() for peer in peers)
        )
        for item in [folder, *folder.glob("*.pem")]:
            os.chown(item, 10001, 10001)


if __name__ == "__main__":
    issue(Path("/identities"))
```

## 5. Read the service instrumentation

### [nexus/metrics.py](nexus/metrics.py)

**Line 1**  The histogram measures server handler duration by RPC name and outcome. The gauge tracks work in progress. Replica lag is the difference between journal and confirmed progress. An unconfirmed worker starts at position −1. Counters record secondary reads, topology changes and retries. No query text or document IDs are used as metric labels.

```python
"""Prometheus instrumentation with bounded labels and process-local admission."""

import threading
from time import monotonic

import grpc
from prometheus_client import Counter, Gauge, Histogram, start_http_server

LATENCY = Histogram(
    "nexus_rpc_seconds",
    "Server RPC latency",
    ["method", "code"],
    buckets=(0.001, 0.002, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2, 4),
)
INFLIGHT = Gauge("nexus_inflight", "Concurrent calls")
LAG = Gauge("nexus_replica_lag", "Unapplied journal entries", ["stream", "member"])
FAILOVERS = Counter("nexus_failovers", "Read retries or use of secondary replica")
CUTOVERS = Counter("nexus_cutovers", "Completed topology migrations")
RETRIES = Counter("nexus_retries", "Search retries after concurrent updates")
```

**Line 22**  The HTTP server exposes metrics on a separate address without authentication. Bind it privately. Build a shared per-process rate limiter with an initial one-second burst.

```python
def expose(address):
    host, port = address.rsplit(":", 1)
    return start_http_server(int(port), addr=host)


class Monitor(grpc.ServerInterceptor):
    def __init__(self, qps=0, writers=()):
        self.limit = qps
        self.tokens = qps
        self.clock = monotonic()
        self.lock = threading.Lock()
        self.writers = set(writers)
```

**Line 35**  Refill tokens in proportion to monotonic elapsed time up to the configured rate. Charge one per accepted request. Zero disables the limit.

```python
    def admit(self):
        if not self.limit:
            return True
        with self.lock:
            now = monotonic()
            self.tokens = min(self.limit, self.tokens + (now - self.clock) * self.limit)
            self.clock = now
            if self.tokens < 1:
                return False
            self.tokens -= 1
            return True
```

**Line 47**  Wrap unary RPCs while preserving the generated serializers. Check the mTLS common name before writes. Abort over-budget calls with RESOURCE_EXHAUSTED. Record duration and decrement the gauge even when the handler fails.

```python
    def intercept_service(self, continuation, details):
        handler = continuation(details)
        if not handler or not handler.unary_unary:
            return handler
        method = details.method.rsplit("/", 1)[-1]

        def invoke(request, ctx):
            start = monotonic()
            INFLIGHT.inc()
            failed = True
            try:
                if method == "Upsert" and self.writers:
                    names = ctx.auth_context().get("x509_common_name", ())
                    if not any(n.decode() in self.writers for n in names):
                        ctx.abort(
                            grpc.StatusCode.PERMISSION_DENIED,
                            "writer identity required",
                        )
                if not self.admit():
                    ctx.abort(grpc.StatusCode.RESOURCE_EXHAUSTED, "rate limit")
                result = handler.unary_unary(request, ctx)
                failed = False
                return result
            finally:
                code = ctx.code() or (
                    grpc.StatusCode.UNKNOWN if failed else grpc.StatusCode.OK
                )
                LATENCY.labels(method, code.name).observe(monotonic() - start)
                INFLIGHT.dec()

        return grpc.unary_unary_rpc_method_handler(
            invoke,
            request_deserializer=handler.request_deserializer,
            response_serializer=handler.response_serializer,
        )


READY = Gauge("nexus_ready", "Managed gateway has a current replica for each group")
```

## 6. Follow the server entry point

The public methods and both managed roles are registered through the original server. The standalone shard now accepts the original text for MiniLM, refuses a managed store and calls a read guard that the Replica subclass overrides.

### [nexus/server.py](nexus/server.py)

**Line 1**  Parse the common dependencies and validate document and query bounds before expensive work.

```python
"""Run a persistent partition or a stateless search coordinator."""

import argparse
import hashlib
import heapq
import logging
import signal
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from time import monotonic

import grpc

from nexus import api_pb2 as pb
from nexus import api_pb2_grpc as rpc
from nexus import metrics, transport
from nexus.index import Index, order, prepare
from nexus.model import Model
from nexus.vectors import MiniLM


def validate(ctx, request):
    if isinstance(request, pb.Document):
        if not request.id.strip() or len(request.id) > 128 or len(request.text) > 65536:
            ctx.abort(grpc.StatusCode.INVALID_ARGUMENT, "invalid ID or document size")
    elif not (
        1 <= request.k <= 100
        and 0 <= request.semantic_weight <= 1
        and len(request.text) <= 512
    ):
        ctx.abort(
            grpc.StatusCode.INVALID_ARGUMENT,
            "check k, semantic weight and query length",
        )
    try:
        return prepare(request.text)
    except ValueError as exc:
        ctx.abort(grpc.StatusCode.INVALID_ARGUMENT, str(exc))
```

**Line 42**  Initialize the embedding backend and rebuild from stored bodies. Put computes a vector before the database commit. The three read methods call check_read under the shard lock.

```python
class Shard(rpc.PartitionServicer):
    def __init__(self, database, corpus, model_dir=None, ann=False):
        self.lock = threading.Lock()
        self.index = Index(MiniLM(model_dir) if model_dir else Model(corpus), ann)
        self.db = sqlite3.connect(database, check_same_thread=False)
        if (
            type(self) is Shard
            and self.db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='watermark'"
            ).fetchone()
        ):
            self.db.close()
            raise ValueError("managed database requires --replica")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS docs(id TEXT PRIMARY KEY, body TEXT NOT NULL)"
        )
        for key, body in self.db.execute("SELECT id, body FROM docs"):
            self.index.put(key, prepare(body), body)

    def Put(self, doc, ctx):
        counts = validate(ctx, doc)
        vector = self.index.embed(counts, doc.text)
        with self.lock:
            try:
                with self.db:
                    self.db.execute(
                        "INSERT OR REPLACE INTO docs VALUES (?,?)", (doc.id, doc.text)
                    )
            except sqlite3.Error:
                logging.getLogger(__name__).exception("write failed")
                ctx.abort(grpc.StatusCode.INTERNAL, "storage failure")
            self.index.put(doc.id, counts, vector=vector)
        return pb.Ack()

    def check_read(self, ctx):
        """Standalone shards do not require a replication position."""

    def Describe(self, q, ctx):
        with self.lock:
            self.check_read(ctx)
            return self.index.stats(q.text)

    def Rank(self, plan, ctx):
        validate(ctx, plan.query)
        with self.lock:
            self.check_read(ctx)
            return pb.Results(hits=self.index.rank(plan.query, plan.stats))

    def Prefix(self, q, ctx):
        with self.lock:
            self.check_read(ctx)
            return pb.Words(terms=self.index.trie.suggest(q.text.casefold(), q.k))

    def close(self):
        self.db.close()
```

**Line 101**  Keep the existing routing and two-round ranking for legacy users. Managed overrides Upsert and wraps Find and Suggest while sharing the global statistics and top-k merge. Count interrupted first rounds.

```python
def route(key, size):
    return (
        int.from_bytes(hashlib.blake2b(key.encode(), digest_size=8).digest(), "big")
        % size
    )


class Coordinator(rpc.SearchServicer):
    def __init__(self, targets, shard_tls_dir=None):
        if len(set(targets)) != len(targets):
            raise ValueError("duplicate shard address")
        self.channels = [transport.channel(t, shard_tls_dir) for t in targets]
        self.shards = [rpc.PartitionStub(ch) for ch in self.channels]
        self.pool = ThreadPoolExecutor(max_workers=32)
        self.write_lock = threading.Lock()
        self.epoch = 0

    def call(self, ctx, method, req, end, shards=None):
        def invoke(shard):
            remaining = min(ctx.time_remaining(), end - monotonic())
            if remaining <= 0:
                raise TimeoutError
            return getattr(shard, method)(req, timeout=remaining)

        try:
            return list(self.pool.map(invoke, shards or self.shards))
        except TimeoutError:
            ctx.abort(grpc.StatusCode.DEADLINE_EXCEEDED, "query budget exhausted")
        except grpc.RpcError as exc:
            ctx.abort(exc.code(), "partition " + method + " failed")

    def Upsert(self, doc, ctx):
        validate(ctx, doc)
        target = self.shards[route(doc.id, len(self.shards))]
        end = monotonic() + 3
        with self.write_lock:
            self.epoch += 1
            return self.call(ctx, "Put", doc, end, [target])[0]

    def Find(self, q, ctx):
        validate(ctx, q)
        end = monotonic() + 3
        # Detect writes between the two rounds without serializing reads.
        for _ in range(3):
            with self.write_lock:
                start = self.epoch
            parts = self.call(ctx, "Describe", q, end)
            if len({s.model for s in parts}) != 1:
                ctx.abort(
                    grpc.StatusCode.FAILED_PRECONDITION, "inconsistent training corpora"
                )
            stats = pb.Stats()
            for part in parts:
                stats.count += part.count
                stats.tokens += part.tokens
                for term, df in part.df.items():
                    stats.df[term] += df
            if start != self.epoch:
                metrics.RETRIES.inc()
                continue
            # A write could populate an empty index before Rank.
            if not stats.count:
                return pb.Results()
            groups = self.call(ctx, "Rank", pb.Plan(query=q, stats=stats), end)
            if start == self.epoch:
                return pb.Results(
                    hits=heapq.nsmallest(
                        q.k, (h for group in groups for h in group.hits), key=order
                    )
                )
        ctx.abort(grpc.StatusCode.ABORTED, "concurrent updates, retry")

    def Suggest(self, q, ctx):
        validate(ctx, q)
        groups = self.call(ctx, "Prefix", q, monotonic() + 3)
        return pb.Words(
            terms=sorted({t for group in groups for t in group.terms})[: q.k]
        )

    def close(self):
        self.pool.shutdown()
        for channel in self.channels:
            channel.close()
```

**Line 186**  Register a gRPC interceptor before listening. An inherited PartitionServicer includes managed replicas. Restrict active RPCs and use the TLS helper from Lesson 9.

```python
def serve(service, address, tls_dir=None, qps=0, writers=()):
    server = grpc.server(
        ThreadPoolExecutor(max_workers=16),
        interceptors=[metrics.Monitor(qps, writers)],
        maximum_concurrent_rpcs=64,
        options=[("grpc.so_reuseport", 0)],
    )
    if isinstance(service, rpc.PartitionServicer):
        rpc.add_PartitionServicer_to_server(service, server)
    else:
        rpc.add_SearchServicer_to_server(service, server)
    port = transport.listen(server, address, tls_dir)
    server.start()
    return server, port
```

**Line 202**  Choose the role with mutually exclusive flags. Require both TLS directories on a protected gateway and restrict writer authorization to TLS-enabled coordinators.

```python
def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--listen", required=True)
    parser.add_argument("--corpus", default="corpus.txt")
    parser.add_argument("--tls-dir", help="listener identity and trusted client roots")
    parser.add_argument(
        "--shard-tls-dir", help="coordinator identity for outbound RPCs"
    )
    parser.add_argument("--model-dir")
    parser.add_argument("--ann", action="store_true")
    parser.add_argument("--metrics", help="private Prometheus bind address")
    parser.add_argument("--qps", type=int, default=0)
    parser.add_argument("--writer-cn", action="append", default=[])
    parser.add_argument("--journal")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--db")
    mode.add_argument("--replica")
    mode.add_argument("--topology")
    mode.add_argument("--shards", nargs="+")
    args = parser.parse_args()
    coordinator = args.shards or args.topology
    if args.qps < 0 or (args.writer_cn and (not coordinator or not args.tls_dir)):
        parser.error(
            "qps must be nonnegative and writer identities require coordinator TLS"
        )
    if not coordinator and args.shard_tls_dir is not None:
        parser.error("--shard-tls-dir applies only to the coordinator")
    if coordinator and (args.tls_dir is None) != (args.shard_tls_dir is None):
        parser.error("provide both TLS directories or neither for the coordinator")
    if bool(args.journal) != bool(args.topology):
        parser.error("provide --journal with --topology")
```

**Line 233**  Start the requested service, optionally expose metrics, and translate SIGHUP into a reload in the main loop. The loop checks migration readiness at 100 ms intervals. Shutdown waits for calls and closes resources.

```python
    if args.topology:
        from nexus.managed import Managed

        service = Managed(args.journal, args.topology, args.shard_tls_dir)
    elif args.shards:
        service = Coordinator(args.shards, args.shard_tls_dir)
    else:
        from nexus.replica import Replica

        factory = Replica if args.replica else Shard
        service = factory(
            args.replica or args.db, args.corpus, args.model_dir, args.ann
        )
    if args.metrics:
        metrics.expose(args.metrics)
    server, port = serve(service, args.listen, args.tls_dir, args.qps, args.writer_cn)
    stop = threading.Event()
    reload_event = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    if args.topology:
        signal.signal(signal.SIGHUP, lambda *_: reload_event.set())
    print(type(service).__name__, "listening on", port, flush=True)
    try:
        while not stop.wait(0.1):
            if args.topology:
                if reload_event.is_set():
                    reload_event.clear()
                    try:
                        service.reload()
                    except (ValueError, KeyError, TypeError, OSError):
                        logging.getLogger(__name__).exception("rejected topology")
                service.tick()
    finally:
        server.stop(4).wait()
        service.close()


if __name__ == "__main__":
    main()
```

## 7. Check dashboards and alerts

Open [Nexus in Grafana](http://127.0.0.1:13000/d/nexus) and [Prometheus targets](http://127.0.0.1:19090/targets). Wait for two scrapes and generate a few queries. Rates and percentiles can be blank when there are no requests in the selected window. The provisioned [dashboard JSON](deploy/panels/nexus.json) plots successful operations, p95 search latency, errors, in-flight work, replica lag and secondary reads. The [data source](deploy/grafana/datasources/source.yaml) uses the internal Prometheus service address. The [dashboard provider](deploy/grafana/dashboards/provider.yaml) reads the mounted JSON.

All five targets reported up during verification. All six panel expressions executed successfully. All four rules evaluated successfully. They have no external notification receiver configured.

### [deploy/prometheus.yml](deploy/prometheus.yml)

```yaml
global:
  scrape_interval: 5s
  evaluation_interval: 10s
rule_files: [/etc/prometheus/alerts.yml]
scrape_configs:
  - job_name: nexus
    static_configs:
      - targets: ["gateway:9100", "east1:9100", "east2:9100", "west1:9100", "west2:9100"]
```

### [deploy/alerts.yml](deploy/alerts.yml)

**Line 1**  Target failure and readiness loss have 30-second minimum durations. Watch sustained lag for a minute. The latency alert uses the 95th percentile of the last five minutes of Find handler durations. Tune thresholds to your objectives.

```yaml
groups:
  - name: nexus
    rules:
      - alert: NexusTargetDown
        expr: up{job="nexus"} == 0
        for: 30s
        labels: {severity: critical}
      - alert: NexusGatewayNotReady
        expr: nexus_ready{instance="gateway:9100"} == 0
        for: 30s
        labels: {severity: critical}
      - alert: NexusReplicaBehind
        expr: nexus_replica_lag > 0
        for: 1m
        labels: {severity: warning}
      - alert: NexusSlowFind
        expr: histogram_quantile(0.95, sum by (le) (rate(nexus_rpc_seconds_bucket{method="Find"}[5m]))) > 0.25
        for: 5m
        labels: {severity: warning}
```

For a controlled failure on the isolated example, stop one replica only. Query with the reader, start that replica again, then check that its lag returns to zero. The last line stops the isolated stack while keeping its named volumes.

```sh
docker compose -f compose.managed.yaml stop east1
docker compose -f compose.managed.yaml run --rm --no-deps reader find "flat tire" --weight 0.6
docker compose -f compose.managed.yaml start east1
curl -fsS http://127.0.0.1:19100/metrics | grep -E 'nexus_(replica_lag|failovers_total|ready)'
docker compose -f compose.managed.yaml --profile monitoring down
```

### [tests/test_observability.py](tests/test_observability.py)

**Line 1**  Use a controlled clock for token refill, fetch a real metrics response and exercise RPC-level authorization with temporary credentials.

```python
from contextlib import closing
from urllib.request import urlopen

import grpc
import pytest

from nexus import api_pb2 as pb
from nexus import api_pb2_grpc as rpc
from nexus import metrics, transport
from nexus.lesson_hardening import pair
from nexus.server import Coordinator, serve


def test_metrics_and_quota(monkeypatch):
    monkeypatch.setattr(metrics, "monotonic", lambda: 10)
    limiter = metrics.Monitor(2)
    assert [limiter.admit() for _ in range(3)] == [True, True, False]
    monkeypatch.setattr(metrics, "monotonic", lambda: 10.5)
    assert limiter.admit()
    http, thread = metrics.expose("127.0.0.1:0")
    try:
        with urlopen(
            f"http://127.0.0.1:{http.server_port}/metrics", timeout=3
        ) as response:
            assert b"nexus_inflight" in response.read()
    finally:
        http.shutdown()
        thread.join()
        http.server_close()


def test_writer_role(tmp_path):
    client, gateway = pair(tmp_path, "reader", "gateway")
    with closing(Coordinator([])) as service:
        server, port = serve(service, "127.0.0.1:0", gateway, writers=["writer"])
        try:
            with transport.channel(f"127.0.0.1:{port}", client) as channel:
                stub = rpc.SearchStub(channel)
                with pytest.raises(grpc.RpcError) as err:
                    stub.Upsert(pb.Document(id="1", text="car"), timeout=3)
                assert err.value.code() == grpc.StatusCode.PERMISSION_DENIED
                assert not stub.Suggest(pb.Query(text="x", k=2), timeout=3).terms
        finally:
            server.stop(0).wait()
```

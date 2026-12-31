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


READY = Gauge("nexus_ready", "Every group can serve the published snapshot")

SNAPSHOT_LAG = Gauge(
    "nexus_snapshot_lag", "Journal entries ahead of the published read position"
)

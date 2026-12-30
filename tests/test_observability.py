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

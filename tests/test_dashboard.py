import json
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from threading import Thread

import pytest

from dashboard.__main__ import Handler
from dashboard.cluster import Demo


@pytest.fixture(scope="module")
def demo():
    with Demo() as cluster:
        yield cluster


def test_demo_search_and_recovery(demo):
    def lookup():
        return demo.action("search", {"text": "observatory"})["hits"]

    demo.action("put", {"id": "moon", "text": "lunar observatory"})
    assert lookup()[0]["id"] == "moon"
    assert demo.action("suggest", {"text": "obser"})["terms"] == ["observatory"]
    before = demo.state()["counters"]
    demo.action("toggle", {"group": "east"})
    assert lookup()[0]["id"] == "moon"
    assert demo.state()["counters"]["failovers"] > before["failovers"]
    demo.action("toggle", {"group": "east"})
    demo.action("migrate", {})
    assert len(demo.state()["replicas"]) == 6
    assert demo.state()["counters"]["cutovers"] == before["cutovers"] + 1
    assert lookup()[0]["id"] == "moon"
    demo.action("put", {"id": "moon", "text": "new telescope"})
    assert lookup() == []
    assert demo.action("snapshot", {}).startswith(b"SQLite format 3")
    assert "PERMISSION_DENIED" in demo.action("permission", {})["message"]


def test_local_bridge(demo):
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.demo = demo
        thread = Thread(target=server.serve_forever)
        thread.start()
        client = HTTPConnection(*server.server_address, timeout=5)
        try:
            for url, expected in [
                ("/", b"Search console"),
                ("/benchmarks", b"replicated-load"),
                ("/metrics", b"nexus_ready"),
            ]:
                client.request("GET", url)
                assert expected in client.getresponse().read()
            for headers, status in [
                ({}, 200),
                ({"Host": "unexpected.test"}, 403),
                ({"Origin": "https://example.org"}, 403),
            ]:
                client.request(
                    "POST",
                    "/api/state",
                    "{}",
                    {"Content-Type": "application/json", **headers},
                )
                response = client.getresponse()
                assert response.status == status
                data = response.read()
                if status == 200:
                    assert json.loads(data)["ready"]
        finally:
            client.close()
            server.shutdown()
            thread.join()

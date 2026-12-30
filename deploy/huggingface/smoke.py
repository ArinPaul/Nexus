"""Check the visitor contract with synthetic input against the disposable Docker build."""

import json
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def request(base, path, body=None, status=200):
    data = None if body is None else json.dumps(body).encode()
    req = Request(base + path, data=data, headers={"Content-Type": "application/json"})
    try:
        response = urlopen(req, timeout=10)
    except HTTPError as exc:
        response = exc
    with response:
        if response.status != status:
            raise RuntimeError(f"{path} returned {response.status} instead of {status}")
        return json.load(response)


def smoke(base):
    for _ in range(90):
        try:
            if request(base, "/healthz")["ready"]:
                break
        except (URLError, RuntimeError, ConnectionError, TimeoutError):
            pass
        time.sleep(1)
    else:
        raise TimeoutError("Dashboard failed to become ready")
    assert len(request(base, "/catalog")) == 2048
    assert request(base, "/trace")[-1]["counters"]["cutovers"] == 1
    assert request(base, "/api/suggest", {"text": "aut"})["terms"]
    result = request(base, "/api/search", {"text": "automobile", "weight": 0.6})
    assert result["hits"] and result["hits"][0]["cosine"] > 0
    probe = "privatedemoterm"
    assert request(base, "/api/preview", {"document": probe, "text": probe})["bm25"] > 0
    assert not request(base, "/api/search", {"text": probe})["hits"]
    state = request(base, "/api/state", {})
    assert state["public"] and state["ready"] and "docs" not in state
    assert all(row["query"] == "Hidden" for row in state["calls"])
    for op in ("toggle", "put", "permission", "migrate", "snapshot"):
        request(base, "/api/" + op, {}, 404)
    request(base, "/metrics", status=404)
    request(base, "/api/search", {"text": "test", "k": 21}, 400)
    request(base, "/api/workload", {})
    request(base, "/api/workload", {}, 429)
    print(
        "Public demo passed search, preview isolation, history, permissions and quota checks."
    )


if __name__ == "__main__":
    smoke(sys.argv[1].rstrip("/"))

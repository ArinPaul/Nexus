from unittest.mock import patch

from nexus import api_pb2 as pb
from nexus.lesson_benchmark import summarize
from nexus.lesson_semantic import collection, search


def test_only_winners_become_messages():
    index = collection()
    expected = search(index, "car", 0.6, k=7)
    assert len(expected) > 1
    with patch("nexus.index.pb.Hit", wraps=pb.Hit) as constructor:
        assert search(index, "car", 0.6, k=1) == expected[:1]
        assert constructor.call_count == 1


def test_lexical_skips_embedding():
    index = collection()
    with patch.object(index.model, "encode") as encode:
        assert search(index, "car", 0)[0].id == "A"
        encode.assert_not_called()


def test_medians_by_configuration():
    rows = [
        {"shards": n, "weight": w, "qps": x * n, "p50_ms": x, "p95_ms": x, "p99_ms": x}
        for n in (1, 2)
        for w in (0, 0.6)
        for x in (1, 90, 3)
    ]
    assert [r["qps"] for r in summarize(rows)] == [3, 3, 6, 6]

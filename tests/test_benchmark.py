from unittest.mock import patch

from benchmarks.repeat import summarize
from nexus import api_pb2 as pb


def test_only_winners_become_messages(semantic_index):
    query = pb.Query(text="car", k=7, semantic_weight=0.6)
    stats = semantic_index.stats(query.text)
    expected = semantic_index.rank(query, stats)
    query.k = 1
    assert len(expected) > 1
    with patch("nexus.index.pb.Hit", wraps=pb.Hit) as constructor:
        assert semantic_index.rank(query, stats) == expected[:1]
        assert constructor.call_count == 1


def test_lexical_skips_embedding(semantic_index):
    index = semantic_index
    with patch.object(index.model, "encode") as encode:
        assert index.rank(pb.Query(text="car", k=2), index.stats("car"))[0].id == "A"
        encode.assert_not_called()


def test_medians_by_configuration():
    rows = [
        {"shards": n, "weight": w, "qps": x * n, "p50_ms": x, "p95_ms": x, "p99_ms": x}
        for n in (1, 2)
        for w in (0, 0.6)
        for x in (1, 90, 3)
    ]
    assert [r["qps"] for r in summarize(rows)] == [3, 3, 6, 6]

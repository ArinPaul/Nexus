from threading import Barrier
from types import SimpleNamespace

import pytest

from nexus import api_pb2 as pb
from nexus.lesson_bm25 import DOCUMENTS
from nexus.lesson_sharding import combine, run
from nexus.server import Coordinator, route


def test_fixed_topology():
    assert [route(key, 2) for key in DOCUMENTS] == [0, 0, 1, 0, 1]
    assert [route(key, 3) for key in DOCUMENTS] == [1, 1, 2, 2, 2]


def test_global_statistics():
    left = pb.Stats(count=3, tokens=8, df={"apple": 3, "banana": 1})
    right = pb.Stats(count=2, tokens=7, df={"apple": 1, "banana": 1})
    assert combine([left, right]) == pb.Stats(
        count=5, tokens=15, df={"apple": 4, "banana": 2}
    )


def test_parallel_rounds():
    rendezvous = Barrier(2, timeout=2)

    def describe(query, timeout):
        rendezvous.wait()
        return pb.Stats(count=1, tokens=1, df={"apple": 1})

    def rank(plan, timeout):
        rendezvous.wait()
        assert plan.stats.df["apple"] == 2
        return pb.Results()

    coordinator = Coordinator([])
    coordinator.shards = [
        SimpleNamespace(Describe=describe, Rank=rank) for _ in range(2)
    ]
    try:
        context = SimpleNamespace(time_remaining=lambda: 4)
        coordinator.Find(pb.Query(text="apple", k=1), context)
    finally:
        coordinator.close()


def test_live_ranking_and_outage(capsys):
    result = run(pb.Query(text="apple banana", k=3))
    assert [hit.id for hit in result.hits] == ["A", "C", "B"]
    assert [hit.score for hit in result.hits] == pytest.approx(
        [1.271032, 0.875469, 0.333106], abs=1e-6
    )
    output = capsys.readouterr().out
    assert "Local merge: A=1.110483  C=0.736170  E=0.654875" in output
    assert "Shard 1 stopped: UNAVAILABLE" in output

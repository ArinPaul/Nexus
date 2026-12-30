from contextlib import closing
from threading import Barrier
from types import SimpleNamespace

import grpc
import pytest

from nexus import api_pb2 as pb
from nexus.managed import owner
from nexus.server import Coordinator, route
from tests.support import cluster


def test_fixed_topology(fruit_docs):
    assert [route(key, 2) for key in fruit_docs] == [0, 0, 1, 0, 1]
    assert [route(key, 3) for key in fruit_docs] == [1, 1, 2, 2, 2]


def test_global_statistics():
    parts = [
        pb.Stats(count=3, tokens=8, df={"apple": 3, "banana": 1}),
        pb.Stats(count=2, tokens=7, df={"apple": 1, "banana": 1}),
    ]

    def respond(ctx, method, request, end):
        if method == "Describe":
            return parts
        assert method == "Rank"
        assert request.stats == pb.Stats(
            count=5, tokens=15, df={"apple": 4, "banana": 2}
        )
        return [pb.Results(), pb.Results()]

    with closing(Coordinator([])) as coordinator:
        coordinator.call = respond
        coordinator.Find(pb.Query(text="apple banana", k=3), None)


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


def test_live_ranking_and_outage(tmp_path, fruit_docs):
    with cluster(tmp_path) as (client, running):
        for key, text in fruit_docs.items():
            client.Upsert(pb.Document(id=key, text=text), timeout=4)
        query = pb.Query(text="apple banana", k=3)
        result = client.Find(query, timeout=4)
        assert [hit.id for hit in result.hits] == ["A", "C", "B"]
        assert [hit.score for hit in result.hits] == pytest.approx(
            [1.271032, 0.875469, 0.333106], abs=1e-6
        )
        running[1][0].stop(0).wait()
        with pytest.raises(grpc.RpcError) as error:
            client.Find(query, timeout=4)
        assert error.value.code() == grpc.StatusCode.UNAVAILABLE


def test_rendezvous_placement():
    old = ("east", "west", "north")
    modulo = moved = 0
    for i in range(10000):
        key = str(i)
        original = owner(key, old)
        assert original == owner(key, tuple(reversed(old)))
        expanded = owner(key, (*old, "south"))
        assert expanded in (original, "south")
        moved += expanded != original
        modulo += route(key, 3) != route(key, 4)
    assert 0 < moved < modulo

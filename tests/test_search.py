import grpc
import pytest

from nexus import api_pb2 as pb
from nexus.index import Index, prepare
from nexus.model import Model
from nexus.server import route
from tests.support import cluster


def test_distributed_parity(tmp_path):
    reference = Index(Model("corpus.txt"))
    with cluster(tmp_path) as (client, _):
        assert not client.Find(pb.Query(text="car", k=1), timeout=4).hits
        for i in range(20):
            key = str(i)
            text = "car road" if route(key, 2) == 0 else "programming code car car"
            reference.put(key, prepare(text))
            client.Upsert(pb.Document(id=key, text=text), timeout=4)
        assert {route(str(i), 2) for i in range(20)} == {0, 1}
        for weight in (0, 0.55, 1):
            q = pb.Query(text="road car", k=7, semantic_weight=weight)
            assert list(client.Find(q, timeout=4).hits) == reference.rank(
                q, reference.stats(q.text)
            )
        assert list(client.Suggest(pb.Query(text="C", k=4), timeout=4).terms) == [
            "car",
            "code",
        ]


def test_restart_and_semantic_recall(tmp_path):
    with cluster(tmp_path) as (client, _):
        for text in ["python", "car"]:
            client.Upsert(pb.Document(id="1", text=text), timeout=4)
    with cluster(tmp_path) as (client, _):
        for term in ("python", "automobile"):
            assert not client.Find(pb.Query(text=term, k=1), timeout=4).hits
        q = pb.Query(text="automobile", k=1, semantic_weight=0.6)
        (hit,) = client.Find(q, timeout=4).hits
        assert hit.id == "1" and hit.bm25 == 0 and hit.cosine > 0.9


def test_errors(tmp_path):
    with cluster(tmp_path) as (client, running):
        for q in [
            pb.Query(k=1),
            pb.Query(text="x", k=101),
            pb.Query(text="x", k=1, semantic_weight=-1),
        ]:
            with pytest.raises(grpc.RpcError) as error:
                client.Find(q, timeout=4)
            assert error.value.code() == grpc.StatusCode.INVALID_ARGUMENT
        running[0][0].stop(0).wait()
        with pytest.raises(grpc.RpcError) as error:
            client.Find(pb.Query(text="car", k=1), timeout=4)
        assert error.value.code() == grpc.StatusCode.UNAVAILABLE

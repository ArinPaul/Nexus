from contextlib import ExitStack

import grpc
import pytest

from nexus import api_pb2 as pb
from nexus import api_pb2_grpc as rpc
from nexus.bench import start


def test_query_bytes():
    payload = bytes.fromhex("0a 02 63 61 10 03")
    query = pb.Query(text="ca", k=3)
    assert query.SerializeToString() == payload
    assert pb.Query.FromString(payload) == query
    assert pb.Query(text="ca", k=0).SerializeToString() == payload[:4]


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    path = tmp_path_factory.mktemp("grpc")
    with ExitStack() as stack:
        target = start(stack, "--db", str(path / "index.db"))
        gateway = start(stack, "--shards", target)
        channel = stack.enter_context(grpc.insecure_channel(gateway))
        stub = rpc.SearchStub(channel)
        stub.Upsert(pb.Document(id="cars", text="car card care cat"), timeout=3)
        yield stub


def test_remote_suggestions(client):
    reply = client.Suggest(pb.Query(text="ca", k=3), timeout=3)
    assert list(reply.terms) == ["car", "card", "care"]
    assert len(reply.SerializeToString()) == 17
    limited = client.Suggest(pb.Query(text="CAR", k=2), timeout=3)
    assert list(limited.terms) == ["car", "card"]


def test_empty_success(client):
    reply = client.Suggest(pb.Query(text="z", k=3), timeout=3)
    assert reply.SerializeToString() == b""


@pytest.mark.parametrize("text,k", [("ca", 0), ("ca", 101), ("", 3)])
def test_invalid_request(client, text, k):
    with pytest.raises(grpc.RpcError) as error:
        client.Suggest(pb.Query(text=text, k=k), timeout=3)
    assert error.value.code() == grpc.StatusCode.INVALID_ARGUMENT


def test_find_uses_indexed_data(client):
    result = client.Find(pb.Query(text="car", k=1), timeout=3)
    assert [hit.id for hit in result.hits] == ["cars"]


def test_unknown_method(tmp_path):
    with ExitStack() as stack:
        target = start(stack, "--db", str(tmp_path / "index.db"))
        channel = stack.enter_context(grpc.insecure_channel(target))
        with pytest.raises(grpc.RpcError) as error:
            rpc.SearchStub(channel).Find(pb.Query(text="car", k=1), timeout=3)
        assert error.value.code() == grpc.StatusCode.UNIMPLEMENTED

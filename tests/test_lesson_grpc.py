import grpc
import pytest

from nexus import api_pb2 as pb
from nexus import api_pb2_grpc as rpc
from nexus.lesson_grpc import local_server


def test_query_bytes():
    payload = bytes.fromhex("0a 02 63 61 10 03")
    query = pb.Query(text="ca", k=3)
    assert query.SerializeToString() == payload
    assert pb.Query.FromString(payload) == query
    assert pb.Query(text="ca", k=0).SerializeToString() == payload[:4]


@pytest.fixture(scope="module")
def client():
    with local_server() as target, grpc.insecure_channel(target) as channel:
        yield rpc.SearchStub(channel)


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


def test_unimplemented_method(client):
    with pytest.raises(grpc.RpcError) as error:
        client.Find(pb.Query(text="car", k=1), timeout=3)
    assert error.value.code() == grpc.StatusCode.UNIMPLEMENTED

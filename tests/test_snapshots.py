"""Exercise visibility boundaries through real loopback RPCs without sleeps."""

import json
from contextlib import ExitStack
from threading import Event

import grpc
import pytest

from nexus import api_pb2 as pb
from nexus import api_pb2_grpc as rpc
from nexus.managed import Managed, members, owner
from nexus.replica import Replica
from nexus.server import serve
from tests.test_managed import wait


@pytest.fixture
def cluster(tmp_path):
    with ExitStack() as stack:

        def start(service):
            server, port = serve(service, "127.0.0.1:0")
            stack.callback(service.close)
            stack.callback(lambda: server.stop(0).wait())
            return f"127.0.0.1:{port}"

        nodes = {}
        groups = {}
        for name in ("east", "west"):
            nodes[name] = [
                Replica(tmp_path / f"{name}{i}.db", "corpus.txt") for i in range(2)
            ]
            groups[name] = [start(node) for node in nodes[name]]
        path = tmp_path / "layout.json"
        path.write_text(json.dumps({"generation": "blue", "groups": groups}))
        hub = Managed(tmp_path / "journal.db", path)
        api = rpc.SearchStub(stack.enter_context(grpc.insecure_channel(start(hub))))
        wait(hub, lambda: hub.ready() and all(m.pos == 0 for m in members(hub.shards)))
        api.Upsert(pb.Document(id="a", text="car road driver"), timeout=3)
        wait(hub, lambda: all(m.pos == 1 for m in members(hub.shards)))
        yield hub, api, nodes


def matches(api, text):
    return [hit.id for hit in api.Find(pb.Query(text=text, k=5), timeout=1).hits]


def test_slow_group_keeps_fast_group_previous_index_readable(cluster, monkeypatch):
    hub, api, nodes = cluster
    fast = owner("a", nodes)
    slow = next(name for name in nodes if name != fast)
    release = Event()

    # Delay both members of the non-owning group, including their empty batches.
    def delayed(original):
        def apply(batch, timeout):
            if batch.position == 2:
                assert release.wait(8)
            return original(batch, timeout=timeout)

        return apply

    for m in members(hub.shards):
        if m.group.name == slow:
            monkeypatch.setattr(m.stub, "Apply", delayed(m.stub.Apply))
    try:
        pending = api.Upsert.future(pb.Document(id="a", text="compiler"), timeout=5)
        wait(
            hub,
            lambda: all(
                m.pos == 2 for m in members(hub.shards) if m.group.name == fast
            ),
        )
        assert hub.visible == 1 and hub.epoch == 2 and hub.ready()
        assert matches(api, "car") == ["a"]
        assert matches(api, "compiler") == []
        assert list(api.Suggest(pb.Query(text="c", k=5), timeout=1).terms) == ["car"]
        assert not pending.done()
    finally:
        release.set()
    pending.result(timeout=3)
    assert matches(api, "compiler") == ["a"]
    assert matches(api, "car") == []


def test_pin_survives_publication_between_rounds(cluster, monkeypatch):
    hub, api, _ = cluster
    paused, release = Event(), Event()
    call = hub.call

    def intercept(ctx, method, req, end, shards=None):
        if method == "Rank" and not paused.is_set():
            paused.set()
            assert release.wait(6)
        return call(ctx, method, req, end, shards)

    monkeypatch.setattr(hub, "call", intercept)
    old = api.Find.future(pb.Query(text="car", k=1), timeout=5)
    try:
        assert paused.wait(2)
        api.Upsert(pb.Document(id="a", text="train"), timeout=1)
        next_write = api.Upsert.future(pb.Document(id="a", text="bridge"), timeout=5)
        wait(hub, lambda: hub.epoch == 3)
        assert hub.visible == 2
        assert matches(api, "train") == ["a"]
        assert not next_write.done()
    finally:
        release.set()
    assert old.result(timeout=2).hits[0].id == "a"
    next_write.result(timeout=2)
    assert matches(api, "bridge") == ["a"]
    assert not hub.pins


def test_embedding_does_not_hold_read_lock(cluster, monkeypatch):
    hub, api, nodes = cluster
    paused, release = Event(), Event()

    def delayed(original):
        def embed(*args):
            paused.set()
            assert release.wait(6)
            return original(*args)

        return embed

    for node in nodes[owner("a", nodes)]:
        monkeypatch.setattr(node.index, "embed", delayed(node.index.embed))
    try:
        pending = api.Upsert.future(pb.Document(id="a", text="compiler"), timeout=5)
        assert paused.wait(2)
        assert matches(api, "car") == ["a"]
        assert hub.visible == 1
    finally:
        release.set()
    pending.result(timeout=2)


def test_queued_writes_leave_capacity_for_reads(cluster):
    hub, api, _ = cluster
    # Hold the append mutex until more than the old 16-worker pool are waiting.
    with hub.append_lock:
        writes = [
            api.Upsert.future(pb.Document(id=str(i), text="test"), timeout=6)
            for i in range(20)
        ]
        assert matches(api, "car") == ["a"]
    for write in writes:
        write.result(timeout=5)
    assert hub.visible == hub.epoch == 21
    assert matches(api, "test")


def test_snapshot_fence_rejects_evicted_position(cluster):
    hub, api, _ = cluster
    for i in range(2):
        api.Upsert(pb.Document(id="a", text=f"version{i}"), timeout=3)
    wait(hub, lambda: all(m.pos == 3 for m in members(hub.shards)))
    group = hub.shards[0]
    with pytest.raises(grpc.RpcError) as exc:
        group.members[0].stub.Describe(
            pb.Query(text="car"),
            metadata=(("nexus-stream", group.stream), ("nexus-position", "1")),
            timeout=1,
        )
    assert exc.value.code() == grpc.StatusCode.UNAVAILABLE


def test_uncached_query_does_not_block_other_reads(cluster, monkeypatch):
    hub, api, nodes = cluster
    entered, release = Event(), Event()
    primary = nodes[owner("a", nodes)][0]
    model = primary.index.model

    def delayed(text):
        entered.set()
        assert release.wait(6)
        return model.encode(text.split())

    monkeypatch.setattr(model, "query", delayed, raising=False)
    pending = api.Find.future(pb.Query(text="car", k=2, semantic_weight=0.6), timeout=5)
    try:
        assert entered.wait(2)
        assert primary.lock.acquire(timeout=0.2)
        primary.lock.release()
        assert matches(api, "car") == ["a"]
        assert list(api.Suggest(pb.Query(text="ca", k=2), timeout=1).terms) == ["car"]
        # Publish a new buffer while the query still holds its old position.
        api.Upsert(pb.Document(id="a", text="compiler"), timeout=1)
        assert hub.visible == 2
        assert matches(api, "car") == []
    finally:
        release.set()
    assert [hit.id for hit in pending.result(timeout=2).hits] == ["a"]

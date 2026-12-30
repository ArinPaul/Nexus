import subprocess
import sys
from contextlib import ExitStack

import grpc
import pytest

from nexus import api_pb2 as pb
from nexus import api_pb2_grpc as rpc
from nexus import transport
from nexus.bench import start
from tests.support import pair


def test_missing_credentials_do_not_fall_back(tmp_path):
    with pytest.raises(FileNotFoundError):
        transport.channel("127.0.0.1:1", tmp_path)


def test_coordinator_refuses_incomplete_tls_config():
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "nexus.server",
            "--listen",
            "127.0.0.1:0",
            "--shards",
            "127.0.0.1:1",
            "--tls-dir",
            "inbound",
        ],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 2
    assert "both TLS directories" in result.stderr


def test_separate_trust_domains(tmp_path):
    folder = tmp_path
    client, gateway = pair(folder, "client", "gateway")
    outbound, shard = pair(folder, "outbound", "shard")
    with ExitStack() as stack:
        worker = start(stack, "--db", str(folder / "index.db"), "--tls-dir", str(shard))
        target = start(
            stack,
            "--shards",
            worker,
            "--tls-dir",
            str(gateway),
            "--shard-tls-dir",
            str(outbound),
        )
        with transport.channel(target, client) as channel:
            public = rpc.SearchStub(channel)
            public.Upsert(pb.Document(id="demo", text="car road"), timeout=4)
            query = pb.Query(text="car", k=1)
            hits = public.Find(query, timeout=4).hits
            assert [hit.id for hit in hits] == ["demo"]

        # Trust the shard but present the public client's identity.
        (client / "trust.pem").write_bytes((shard / "cert.pem").read_bytes())
        with transport.channel(worker, client) as channel:
            with pytest.raises(grpc.RpcError) as error:
                rpc.PartitionStub(channel).Describe(query, timeout=4)
            assert error.value.code() == grpc.StatusCode.UNAVAILABLE
        with transport.channel(worker, outbound) as channel:
            stats = rpc.PartitionStub(channel).Describe(query, timeout=4)
            assert stats.count == 1

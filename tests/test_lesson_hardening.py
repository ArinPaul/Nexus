import subprocess
import sys

import pytest

from nexus import transport
from nexus.lesson_hardening import exercise, migration, placement


def test_rendezvous_placement():
    old = ("east", "west", "north")
    for i in range(500):
        key = str(i)
        ranking = placement(key, old)
        assert ranking == placement(key, reversed(old))
        expanded = placement(key, (*old, "south"))
        assert [node for node in expanded if node != "south"] == ranking
    modulo, rendezvous = migration()
    assert 0 < rendezvous < modulo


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


def test_separate_trust_domains(tmp_path, capsys):
    exercise(tmp_path)
    output = capsys.readouterr().out
    assert "coordinator -> shard: demo" in output
    assert "Public client -> shard: UNAVAILABLE" in output
    assert "Coordinator identity -> shard: 1 document" in output

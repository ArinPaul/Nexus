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


def test_latency_tables_match_saved_report():
    import json
    from pathlib import Path

    readme = Path("README.md").read_text()
    text = Path("docs/benchmarking.md").read_text()
    for name in ("replicated-load", "snapshot-load"):
        report = json.loads(Path(f"benchmarks/{name}.json").read_text())
        summary = (
            f"](benchmarks/{name}.json) | {report['successful_per_s']:,.1f} | "
            f"{report['ingest_per_s']:,.1f} | {report['find']['p95_ms']:.2f} | "
            f"{report['upsert']['p99_ms']:.2f} |"
        )
        assert summary in readme
        for op in ("find", "suggest", "upsert"):
            row = report[op]
            cells = [f"{row['count']:,}"] + [
                f"{row[f'p{p}_ms']:.2f}" for p in (50, 95, 99)
            ]
            assert "| " + " | ".join(cells) + " |" in text


def test_quality_report_is_reproducible():
    import json
    from pathlib import Path

    import pytest

    from benchmarks.quality import evaluate
    from nexus.vectors import REVISION, MiniLM

    if not Path("data/minilm/model.onnx").is_file():
        pytest.skip("run python -m nexus.vectors")
    saved = json.loads(Path("benchmarks/quality.json").read_text())
    assert saved.pop("minilm_revision") == REVISION
    assert evaluate(MiniLM("data/minilm")) == saved


def test_search_profiles_match_saved_report():
    import json
    from pathlib import Path

    report = json.loads(Path("benchmarks/profiles.json").read_text())
    readme = Path("README.md").read_text()
    for label, key in (
        ("District, 0.1% match", "district"),
        ("City, 1% match", "city"),
        ("River, 100% match", "river"),
        ("SciFact BM25", "scifact_bm25"),
        ("SciFact hybrid, weight 0.6", "scifact_hybrid"),
        ("SciFact hybrid, weight 0.2", "scifact_tuned"),
    ):
        row = report["profiles"][key]
        assert row["successes"] == row["requests"]
        assert (
            f"| {label} | {row['requests']:,} | {row['successful_per_s']:,.1f} | "
            f"{row['p95_ms']:.2f} | {row['p99_ms']:.2f} |"
        ) in readme

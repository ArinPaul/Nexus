"""Exercise retrieval evaluation without requiring an external dataset in CI."""

import json
from pathlib import Path

from benchmarks.scifact import disjoint_train, rankings, rrf
from nexus import api_pb2 as pb


def test_filter_overlapping_queries_across_ids():
    queries = {"a": "Some Claim!", "b": "Some other claim", "c": "some claim"}
    train = {"a": {"1"}, "b": {"2"}}
    assert disjoint_train(queries, train, {"c": {"3"}}) == {"b": {"2"}}


def test_rrf_uses_one_based_ranks_and_breaks_ties_by_id():
    # At c=1, two second places score 1/3, ahead of a lone first at 1/4.
    assert rrf(["z", "b"], ["a", "b"], 1, 0.5) == ["b", "a", "z"]
    assert rrf(["z", "b"], ["a", "b"], 1, 0.75) == ["a", "b", "z"]
    assert rrf([], ["c", "b"], 60, 0.5) == ["c", "b"]


def test_precomputed_query_matches_live_ranker(semantic_index):
    text = "car"
    vector = semantic_index.model.encode([text])
    modes = dict(rankings(semantic_index, text, vector, [0.6], [(1, 0.5)]))
    for mode, w in (("bm25", 0), ("minilm", 1), ("linear-0.6", 0.6)):
        q = pb.Query(text=text, k=100, semantic_weight=w)
        assert modes[mode] == [
            hit.id for hit in semantic_index.rank(q, semantic_index.stats(text))
        ]


def test_saved_selection_uses_training_ndcg():
    report = json.loads(Path("benchmarks/scifact.json").read_text())
    scores = report["train"]
    for prefix, chosen in (
        ("linear-", f"linear-{report['linear_weight']}"),
        ("rrf-", f"rrf-{report['rrf_constant']}-{report['rrf_weight']}"),
    ):
        assert scores[chosen]["ndcg@10"] == max(
            s["ndcg@10"] for name, s in scores.items() if name.startswith(prefix)
        )
        assert chosen in report["test"]


def test_scifact_table_matches_held_out_scores():
    report = json.loads(Path("benchmarks/scifact.json").read_text())
    readme = Path("README.md").read_text()
    assert report["test_queries"] == 300
    for label, mode in (
        ("BM25", "bm25"),
        ("MiniLM", "minilm"),
        ("Linear hybrid, weight 0.6", "linear-0.6"),
        ("Linear hybrid, tuned weight 0.2", "linear-0.2"),
        ("Reciprocal rank fusion, equal weights, constant 1", "rrf-1-0.5"),
    ):
        row = report["test"][mode]
        assert f"| {label} | {row['recall@10']:.4f} | {row['ndcg@10']:.4f} |" in readme

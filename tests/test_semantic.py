import math

import numpy as np
import pytest

from benchmarks.relevance import metrics
from nexus import api_pb2 as pb


def search(index, text, weight, k=2):
    query = pb.Query(text=text, k=k, semantic_weight=weight)
    return index.rank(query, index.stats(text))


def test_metrics_reward_early_hits():
    assert metrics([], {"A"}, 2) == (0, 0)
    assert metrics(["B", "A"], {"A"}, 2) == pytest.approx((1, 1 / math.log2(3)))
    assert metrics(["A", "B"], {"B", "A", "C"}, 2) == pytest.approx((2 / 3, 1))


def test_semantic_recall_and_unknown_words(semantic_index):
    index = semantic_index
    assert not search(index, "automobile", 0)
    assert {h.id for h in search(index, "automobile", 0.6)} == {"A", "B"}
    assert not np.any(index.vectors["G"])
    assert not search(index, "bicycle", 1)
    assert search(index, "bicycle", 0.6)[0].id == "G"


def test_hybrid_formula(semantic_index):
    index = semantic_index
    hit = search(index, "car", 0.6)[0]
    assert hit.id == "A"
    assert np.linalg.norm(index.vectors["A"]) == pytest.approx(1)
    assert hit.score == pytest.approx(
        0.4 * hit.bm25 / (1 + hit.bm25) + 0.6 * hit.cosine
    )

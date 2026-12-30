from pathlib import Path

import numpy as np
import pytest

from nexus import api_pb2 as pb
from nexus.index import Index, prepare
from nexus.lesson_vectors import evaluate
from nexus.model import Model
from nexus.vectors import Graph, MiniLM

pytest.importorskip("faiss")


def test_graph_filters_replaced_rows_and_handles_empty():
    graph = Graph(2)
    x, y = np.eye(2)
    assert graph.candidates(x, 2) == []
    graph.put("A", x)
    graph.put("B", x)
    graph.put("A", y)
    assert graph.candidates(x, 1) == ["B"]
    assert graph.candidates(y, 1) == ["A"]


def test_rebuild_preserves_postings():
    index = Index(Model("corpus.txt"), ann=True)
    for i in range(90):
        index.put("A", prepare("car" if i % 2 == 0 else "code"))
    assert len(index.graph.keys) < 65
    assert not index.trie.suggest("car", 1)
    assert (
        index.rank(
            pb.Query(text="code", k=1, semantic_weight=0.6), index.stats("code")
        )[0].id
        == "A"
    )


@pytest.mark.skipif(
    not Path("data/minilm/model.onnx").exists(), reason="run python -m nexus.vectors"
)
def test_minilm():
    model = MiniLM("data/minilm")
    assert len(model.tokenizer.encode("word " * 500).ids) == 256
    assert model.query("car").shape == (384,)
    assert model.query("car") @ model.query("automobile") > 0.7
    assert evaluate()[0.6] >= 8

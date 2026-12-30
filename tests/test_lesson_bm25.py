import math

import pytest

from nexus import api_pb2 as pb
from nexus.index import Index, prepare
from nexus.lesson_bm25 import DOCUMENTS, explain
from nexus.model import Model


@pytest.fixture
def index():
    collection = Index(Model("corpus.txt"))
    for key, text in DOCUMENTS.items():
        collection.put(key, prepare(text))
    return collection


def test_hand_calculation(index):
    query = pb.Query(text="apple banana", k=5)
    hits = index.rank(query, index.stats(query.text))
    apple = math.log(4 / 3)
    banana = math.log(12 / 5)
    assert [hit.id for hit in hits] == ["A", "C", "B", "D", "E"]
    assert [hit.score for hit in hits] == pytest.approx(
        [apple * 11 / 8 + banana, banana, apple * 22 / 19, apple, apple * 22 / 25]
    )


def test_duplicate_terms_and_cutoff(index):
    query = pb.Query(text="APPLE apple banana", k=2)
    hits = index.rank(query, index.stats(query.text))
    assert [hit.id for hit in hits] == ["A", "C"]
    assert hits[0].score == pytest.approx(1.271032)


def test_tie_break(index):
    index.put("0", prepare("banana orange orange"))
    query = pb.Query(text="banana", k=2)
    hits = index.rank(query, index.stats(query.text))
    assert [hit.id for hit in hits] == ["0", "A"]


@pytest.mark.parametrize("text", ["apple banana", "pear plum", "mango"])
def test_explanation(text, capsys):
    explain(text)
    output = capsys.readouterr().out
    assert "All matches and scores agree" in output
    assert ("No matches" in output) == (text == "mango")

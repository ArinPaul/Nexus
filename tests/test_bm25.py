import math

import pytest

from nexus import api_pb2 as pb
from nexus.index import Index, prepare
from nexus.model import Model


@pytest.fixture
def index(fruit_docs):
    collection = Index(Model("corpus.txt"))
    for key, text in fruit_docs.items():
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


def test_bm25():
    idx = Index(Model("corpus.txt"))
    idx.put("a", prepare("Car car"))
    idx.put("b", prepare("truck bus"))
    q = pb.Query(text="CAR", k=2)
    (hit,) = idx.rank(q, idx.stats(q.text))
    assert hit.score == pytest.approx(math.log(2) * 2 * 2.2 / 3.2)


@pytest.mark.parametrize(
    ("text", "ids"), [("apple banana", "ACBDE"), ("pear plum", "DE"), ("mango", "")]
)
def test_posting_scores_match_forward_scan(index, text, ids):
    query = pb.Query(text=text, k=5)
    stats = index.stats(text)
    hits = index.rank(query, stats)
    assert [h.id for h in hits] == list(ids)
    for hit in hits:
        expected = 0.0
        for term in prepare(text):
            tf = index.forward[hit.id][term]
            if tf:
                idf = math.log((stats.count + 1) / (stats.df[term] + 0.5))
                norm = 0.25 + 0.75 * index.length[hit.id] / (stats.tokens / stats.count)
                expected += idf * 2.2 / (1 + 1.2 * norm / tf)
        assert hit.score == pytest.approx(expected)

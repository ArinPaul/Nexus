import pytest

from nexus.index import Index, prepare
from nexus.model import Model, tokenize


def test_token_boundaries():
    assert tokenize("Straße, STRASSE! car-road v2_x") == [
        "strasse",
        "strasse",
        "car",
        "road",
        "v2_x",
    ]


def test_word_limits():
    word = "a" * 128
    assert prepare(word) == {word: 1}
    for invalid in ("", "!!!", word + "a"):
        with pytest.raises(ValueError):
            prepare(invalid)


def test_replacing_a_document():
    index = Index(Model("corpus.txt"))
    index.put("A", prepare("Car, CAR! Road."))
    index.put("B", prepare("Car driver"))
    assert index.postings["car"] == {"A": 2, "B": 1}
    assert index.stats("car").df["car"] == 2
    assert index.total == 5

    index.put("A", prepare("Python code"))
    assert index.postings["car"] == {"B": 1}
    assert "road" not in index.postings
    assert index.stats("car").df["car"] == 1
    assert index.total == 4

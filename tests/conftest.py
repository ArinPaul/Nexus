import pytest

from nexus.index import Index, prepare
from nexus.model import Model


@pytest.fixture
def fruit_docs():
    return {
        "A": "apple apple banana",
        "B": "apple orange",
        "C": "banana orange orange",
        "D": "apple pear plum",
        "E": "apple pear plum peach",
    }


@pytest.fixture
def semantic_index():
    documents = {
        "A": "car road driver",
        "B": "vehicle highway transport",
        "C": "python code compiler",
        "D": "programming language developer",
        "E": "inverted index ranking",
        "F": "document query search",
        "G": "bicycle repair",
    }
    index = Index(Model("corpus.txt"))
    for key, text in documents.items():
        index.put(key, prepare(text))
    return index

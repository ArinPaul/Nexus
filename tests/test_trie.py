from unittest.mock import patch

from nexus.index import Index, Trie, prepare
from nexus.model import Model


def test_shared_prefix_allocations():
    root = Trie()
    with patch("nexus.index.Trie", wraps=Trie) as constructor:
        for word in ("car", "card", "care", "cat", "car"):
            root.add(word)
        assert constructor.call_count == 6
    assert root.suggest("ca", 10) == ["car", "card", "care", "cat"]


def test_internal_word_and_pruning():
    root = Trie()
    root.add("car")
    root.add("card")
    root.discard("car")
    assert root.suggest("car", 2) == ["card"]
    root.discard("card")
    assert root.children == {}


def test_prefix_matches_sorted_vocabulary():
    root = Trie()
    words = ["cat", "café", "car", "cabin", "card", "care", "car", "can", "ca"]
    for word in words:
        root.add(word)
    for prefix in ("c", "ca", "car", "card", "caf", "cab", "z"):
        matches = [word for word in sorted(set(words)) if word.startswith(prefix)]
        for k in (1, 2, 10):
            assert root.suggest(prefix, k) == matches[:k]


def test_word_survives_until_last_posting_is_removed():
    index = Index(Model("corpus.txt"))
    index.put("A", prepare("car card care"))
    index.put("B", prepare("card cat"))
    assert index.trie.suggest("ca", 3) == ["car", "card", "care"]
    index.put("A", prepare("care"))
    assert index.trie.suggest("ca", 3) == ["card", "care", "cat"]
    index.put("B", prepare("cat"))
    assert index.trie.suggest("ca", 3) == ["care", "cat"]


def test_trie_update():
    idx = Index(Model("corpus.txt"))
    idx.put("x", prepare("sea search secret"))
    idx.put("y", prepare("search"))
    assert idx.trie.suggest("se", 2) == ["sea", "search"]
    idx.put("x", prepare("car"))
    assert idx.trie.suggest("se", 3) == ["search"]
    assert idx.total == 2
    assert idx.postings["search"] == {"y": 1}

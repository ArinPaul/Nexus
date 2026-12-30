# Lesson 1 · From text to an inverted index

How can a search engine find every document containing **car** without opening every document at query time?

## 1. Check your starting point

Run these commands from the project folder. They only inspect the environment.

```sh
git status -sb
git log -1 --oneline
.venv/bin/python -V
```

The first command shows your branch and changed files. The second identifies the latest local commit. The third checks the Python version inside this project's isolated environment. On this Mac it printed Python 3.13.9. Calling the interpreter by path works without shell activation.

## 2. Read the two smallest functions

From [model.py](nexus/model.py) and [index.py](nexus/index.py), here are the two steps that convert a string into frequencies.

```python
def tokenize(text):
    return re.findall(r"\w+", text.casefold())


def prepare(text):
    terms = tokenize(text)
    if not terms or max(map(len, terms)) > 128:
        raise ValueError("expected words of 1 to 128 characters")
    return Counter(terms)
```

* **casefold** handles capitalization, including the German ß in Straße, which folds to ss.
* **findall** returns successive matches. The raw string preserves the backslash for the regular expression. The pattern matches one or more word characters. Digits and underscores survive. A hyphen splits words. This also means C++ becomes c, a limitation for code search.
* **not terms** catches empty lists. Python short-circuits the or expression, so max never sees an empty sequence.
* **map** applies len to each token. The longest token can be 128 characters. A longer one raises ValueError.
* **Counter** groups identical tokens and records their frequencies. Repetitions matter to BM25.

## 3. Run a real index in memory

```sh
.venv/bin/python -m nexus.lesson
```

The -m flag runs a module in its package. Here is the entire [example](nexus/lesson.py).

```python
"""Trace the same indexing operations used by a Nexus shard."""

from nexus.index import Index, prepare
from nexus.model import Model, tokenize


def main():
    index = Index(Model("corpus.txt"))
    documents = [
        ("A", "Car, CAR! Road."),
        ("B", "Car driver"),
        ("A", "Python code"),
    ]
    for key, text in documents:
        print(f"\n{key} <- {text}")
        print("Tokens:", tokenize(text))
        counts = prepare(text)
        print("Counts:", dict(counts))
        index.put(key, counts)
        print("Postings:", dict(index.postings))
        print("Total tokens:", index.total)


if __name__ == "__main__":
    main()
```

1. Import the same functions and classes used by the shard. The opening string documents the module.
2. Model reads the training examples. Index creates the empty dictionaries, trie and vector store. The training examples do not enter the searchable collection.
3. A list of pairs preserves the two separate writes to A. A dictionary with duplicate keys would lose the first A before we could observe it.
4. The loop unpacks each pair into key and text. The f-string inserts those values into the output. The newline separates writes.
5. Print tokens separately for teaching. prepare tokenizes again internally. The shard needs only the prepare call.
6. Convert Counter to a plain dictionary for display. Pass the original counts to put, then inspect the changed index.
7. The main guard runs the example only when launched directly as a program. Importing the module does not create an index.

## 4. Predict the last line before looking

What happens to the total when A changes from three tokens to two?

```text
A <- Car, CAR! Road.
Tokens: ['car', 'car', 'road']
Counts: {'car': 2, 'road': 1}
Postings: {'car': {'A': 2}, 'road': {'A': 1}}
Total tokens: 3

B <- Car driver
Tokens: ['car', 'driver']
Counts: {'car': 1, 'driver': 1}
Postings: {'car': {'A': 2, 'B': 1}, 'road': {'A': 1}, 'driver': {'B': 1}}
Total tokens: 5

A <- Python code
Tokens: ['python', 'code']
Counts: {'python': 1, 'code': 1}
Postings: {'car': {'B': 1}, 'driver': {'B': 1}, 'python': {'A': 1}, 'code': {'A': 1}}
Total tokens: 4
```

The forward index answers “Which words occur in A?” The inverted index answers “Which documents contain car?” The inner dictionary is a posting list represented as document ID to term frequency.

| After write | Occurrences of car in A | Occurrences in B | Documents containing car | Total tokens |
|---|---:|---:|---:|---:|
| A | 2 | 0 | 1 | 3 |
| B | 2 | 1 | 2 | 5 |
| Replace A | 0 | 1 | 1 | 4 |

After B, **term frequency** for car in A is 2. **Document frequency** for car is also 2, because it appears in two distinct documents. The corpus contains three occurrences of car. BM25 uses both frequencies for different purposes.

The replacement subtracts A's old length and adds its new length. The arithmetic is 5 − 3 + 2 = 4. B keeps its posting for car. Road disappears because its last document disappeared.

A dictionary lookup finds the posting in expected constant time. Reading all matches still takes time proportional to the number of matching documents. This distinction matters for very common terms.

## 5. Check the claims with tests

```sh
.venv/bin/python -m pytest -q tests/test_index.py
make check
```

The first command runs only these [three tests](tests/test_index.py). The second regenerates the protobuf bindings, runs the full suite including local gRPC servers, and checks style.

```python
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
```

Pytest discovers functions beginning with test_. Each assert describes an expected result. The first test fixes the expected word boundaries. The second accepts exactly 128 characters and checks three invalid cases. The raises context succeeds only if the expected exception occurs. The third verifies the postings, document frequencies and length totals before and after replacement.

## 6. Try one change

In the example, replace the final text with “Road road driver”. Predict the new posting for driver and the total token count. Run the example again. Both A and B should contribute one driver each, and the collection should contain five tokens. Restore the example text afterwards to match this lesson.

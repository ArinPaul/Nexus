# Lesson 2 · Why BM25 puts one result above another

[Lesson 1](LESSON_01.md) gave us a list of matching documents. Now we need an order. For the query **apple banana**, would you put C or B first? Each contains just one query word, and B is shorter.

| ID | Text | Length | Apple count | Banana count |
|---|---|---:|---:|---:|
| A | apple apple banana | 3 | 2 | 1 |
| B | apple orange | 2 | 1 | 0 |
| C | banana orange orange | 3 | 0 | 1 |
| D | apple pear plum | 3 | 1 | 0 |
| E | apple pear plum peach | 4 | 1 | 0 |

## 1. Run the experiment

From the project root, use the virtual environment created in Lesson 1.

```sh
.venv/bin/python -m nexus.lesson_bm25
.venv/bin/python -m nexus.lesson_bm25 apple
.venv/bin/python -m nexus.lesson_bm25 "pear plum"
.venv/bin/python -m nexus.lesson_bm25 mango
```

The first command runs the default example. The second isolates one word. The third demonstrates a multiword argument, so keep the quotation marks. The fourth tries an unknown term. Everything runs in memory. The exercise uses local protobuf classes and the real index without starting any servers or touching saved documents.

## 2. Work out the score on paper

BM25 adds a contribution for each distinct query term that occurs in the document. There are several BM25 variants. Here we unpack the particular choices in Nexus. The formulas below explain the computation, including where the constants enter. The constants are modeling choices.

### How rare is the term?

Let N be the number of documents and df the number containing the term. Our inverse document frequency uses the natural logarithm. Adding 0.5 to the counts of matching and nonmatching documents smooths the ratio. Adding 1 inside the logarithm keeps common words positively weighted.

```text
IDF = ln(1 + (N − df + 0.5) / (df + 0.5))
    = ln((df + 0.5 + N − df + 0.5) / (df + 0.5))
    = ln((N + 1) / (df + 0.5))
```

The first expression is the one in the ranker. The last expression is the one in the lesson. They give the same mathematical value.

* Apple appears five times across four documents. Use df = 4. IDF = ln(6 / 4.5) = ln(4/3) ≈ 0.287682.
* Banana appears twice across two documents. Use df = 2. IDF = ln(6 / 2.5) = ln(12/5) ≈ 0.875469.

A rare word helps distinguish documents. An absent word such as mango has a positive IDF but zero matches and contributes no points.

### How long is the document?

The five documents contain 15 tokens, so the average length is 15 / 5 = 3. Divide each length by the average. Then blend that ratio with 1 using b = 0.75.

```text
norm = (1 − b) + b × length / average_length
     = 0.25 + 0.75 × length / 3
```

Length 2 gives 0.75, length 3 gives 1, and length 4 gives 1.25. Setting b to zero would ignore length. Setting it to one would use the entire length ratio. This is a soft adjustment for the extra chances a longer document has to mention a word.

### How often does the term occur?

Let tf be its frequency in one document. Start with tf / (tf + k1 × norm), a fraction that rises toward 1 as tf increases for a fixed norm. Multiply by 1 + k1 so one occurrence at average length has a factor of exactly 1. Nexus uses k1 = 1.2.

```text
factor = tf × (1 + k1) / (tf + k1 × norm)
points = IDF × factor
score  = sum of points over distinct query terms
```

For tf greater than zero, divide the numerator and denominator by tf to obtain the equivalent factor (1 + k1) / (1 + k1 × norm / tf) used in the exercise. Skip missing terms before this division.

At average length, tf values 1, 2 and 3 yield factors 1, 1.375 and 1.5714. The second occurrence adds 0.375 while the third adds only 0.1964. This is **saturation**. With the length adjustment held fixed the factor approaches 2.2.

### Calculate every result

| ID | Apple contribution | Banana contribution | Total |
|---|---:|---:|---:|
| A | 0.287682 × 4.4 / 3.2 | 0.875469 × 1 | 1.271032 |
| C | 0 | 0.875469 × 1 | 0.875469 |
| B | 0.287682 × 2.2 / 1.9 | 0 | 0.333106 |
| D | 0.287682 × 1 | 0 | 0.287682 |
| E | 0.287682 × 2.2 / 2.5 | 0 | 0.253160 |

The totals use unrounded values. A score above 1 is valid. BM25 scores are ranking values for a query, not probabilities.

* **C versus B**. Banana's rarity outweighs B's length advantage.
* **A versus D**. Compare only the apple column. Length stays fixed. Two occurrences earn 37.5% more apple points than one.
* **B versus E**. Both have one apple. The shorter document gets more credit.

## 3. Read the engine

Here is the lexical scoring section from [Index.rank](nexus/index.py). The rest of that method supports hybrid ranking and top-k selection.

```python
    def rank(self, q, stats):
        scores = defaultdict(float)
        avg = stats.tokens / max(stats.count, 1)
        k1, b = 1.2, 0.75
        terms = prepare(q.text)
        for term in terms:
            df = stats.df[term]
            idf = math.log1p((stats.count - df + 0.5) / (df + 0.5))
            for key, tf in self.postings.get(term, {}).items():
                norm = 1 - b + b * self.length[key] / avg
                scores[key] += idf * tf * (1 + k1) / (tf + k1 * norm)
```

1. defaultdict(float) starts each unseen document at zero. The average uses at least 1 as a divisor for an empty collection.
2. prepare returns a Counter. Looping over it visits distinct words. Repeating apple in a query does not double its lexical contribution in Nexus.
3. stats.df supplies the document frequency. math.log1p(x) computes ln(1 + x).
4. Each posting supplies a document ID and its term frequency. An absent term produces an empty dictionary. The engine visits only matching postings.
5. The last line adds that word's contribution to the running score. For pure BM25 the engine orders hits by descending score and then ascending ID, keeping at most k. The result count k and the saturation constant k1 are unrelated.
6. In a distributed search, the coordinator adds the per-shard document counts, token totals and document frequencies before ranking. Each shard uses those shared statistics and its own local postings. Otherwise the same word could be weighted differently on different shards.

## 4. Read the complete runnable example

The [lesson module](nexus/lesson_bm25.py) uses a deliberately simple second calculation. It scans the small forward index and checks its output against the inverted index.

**Lines 1–18**  Import the argument parser, math functions and project classes. The module docstring doubles as command help. DOCUMENTS keeps the text and stable ID of each example together.

```python
"""Explain each lexical contribution and check it against the Nexus ranker."""

import argparse
import math

from nexus import api_pb2 as pb
from nexus.index import Index, prepare
from nexus.model import Model

DOCUMENTS = {
    "A": "apple apple banana",
    "B": "apple orange",
    "C": "banana orange orange",
    "D": "apple pear plum",
    "E": "apple pear plum peach",
}
```

**Lines 19–29**  Prepare the query and insert the five documents. The training file initializes the model required by Index. It adds no searchable documents. Read the collection statistics and create an empty dictionary to accumulate points. The .2f format displays two decimal places.

```python
def explain(text):
    terms = prepare(text)
    index = Index(Model("corpus.txt"))
    for key, body in DOCUMENTS.items():
        index.put(key, prepare(body))

    stats = index.stats(text)
    avg = stats.tokens / stats.count
    print(f"N={stats.count}  tokens={stats.tokens}  avgdl={avg:.2f}")
    k1, b = 1.2, 0.75
    totals = {}
```

**Lines 30–46**  Loop over unique query terms. The forward map holds a Counter per document, which returns zero for a missing term. Skip zero counts, apply the equivalent formulas above and add the contribution. The get call supplies 0.0 on the first match. Printing six decimals does not round the values used for comparisons.

```python
    for term in terms:
        df = stats.df[term]
        idf = math.log((stats.count + 1) / (df + 0.5))
        print(f"\n{term}  df={df}  idf={idf:.6f}")
        for key, counts in index.forward.items():
            tf = counts[term]
            if not tf:
                continue
            length = index.length[key]
            norm = 1 - b + b * length / avg
            factor = (k1 + 1) / (1 + k1 * norm / tf)
            points = idf * factor
            totals[key] = totals.get(key, 0.0) + points
            print(
                f"  {key}  tf={tf}  len={length}  norm={norm:.2f}"
                f"  factor={factor:.6f}  points={points:.6f}"
            )
```

**Lines 48–59**  Ask Nexus for up to five hits with semantic scoring disabled. Compare the sets of IDs so a missing or extra match cannot pass silently. Enumerate starts at position one. The relative tolerance allows tiny floating-point differences between equivalent formulas. A mismatch raises an exception naming the document.

```python
    query = pb.Query(text=text, k=len(DOCUMENTS), semantic_weight=0)
    hits = index.rank(query, stats)
    if set(totals) != {hit.id for hit in hits}:
        raise AssertionError("The matching document IDs differ")
    print("\nRanked results")
    for rank, hit in enumerate(hits, start=1):
        if not math.isclose(totals[hit.id], hit.score, rel_tol=1e-12):
            raise AssertionError(f"Score mismatch for {hit.id}")
        print(f"{rank}. {hit.id}  {hit.score:.6f}")
    if not hits:
        print("No matches")
    print("All matches and scores agree with Index.rank.")
```

**Lines 62–73**  The optional query defaults to apple banana. Argparse displays the message from prepare if input is invalid. The main guard keeps the command from running automatically when tests import explain.

```python
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("query", nargs="?", default="apple banana")
    args = parser.parse_args()
    try:
        explain(args.query)
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
```

### Recorded default run

```text
N=5  tokens=15  avgdl=3.00

apple  df=4  idf=0.287682
  A  tf=2  len=3  norm=1.00  factor=1.375000  points=0.395563
  B  tf=1  len=2  norm=0.75  factor=1.157895  points=0.333106
  D  tf=1  len=3  norm=1.00  factor=1.000000  points=0.287682
  E  tf=1  len=4  norm=1.25  factor=0.880000  points=0.253160

banana  df=2  idf=0.875469
  A  tf=1  len=3  norm=1.00  factor=1.000000  points=0.875469
  C  tf=1  len=3  norm=1.00  factor=1.000000  points=0.875469

Ranked results
1. A  1.271032
2. C  0.875469
3. B  0.333106
4. D  0.287682
5. E  0.253160
All matches and scores agree with Index.rank.
```

## 5. Check the math and edge cases

The [test file](tests/test_lesson_bm25.py) runs six cases. The fixture builds a fresh index for each test requesting it. The first test uses the simplified fractions from the table and checks both order and scores. The second repeats a query term and limits the response to two hits. The third inserts a document with the ID 0 last. A, C and 0 tie on banana, so 0 and A must win the two places by string order.

The final function runs three times with different inputs. Pytest's capsys fixture captures printed output. Any disagreement between the two implementations raises an exception before the success message.

```python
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
```

```sh
.venv/bin/python -m pytest -q tests/test_lesson_bm25.py
make check
```

The first command runs only this lesson's tests. The second regenerates the gRPC bindings, runs all tests and checks code style.

## 6. Predict an unfamiliar ranking

Which wins for the query **apple peach**, A or E? A repeats apple and E is longer. Run the command after making your prediction.

```sh
.venv/bin/python -m nexus.lesson_bm25 "apple peach"
```

<details>
<summary>Show the answer</summary>

E wins. Peach occurs in only one document. Its IDF is ln(6 / 1.5) = ln(4). E scores 0.88 × (ln(4/3) + ln(4)) ≈ 1.473099, while A receives only the apple points, about 0.395563.

</details>

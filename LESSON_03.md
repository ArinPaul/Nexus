# Lesson 3 · Trie autocomplete

[Lesson 1](LESSON_01.md) built a vocabulary. [Lesson 2](LESSON_02.md) ranked documents for complete query words. Now imagine the user has typed only **ca**. Which words can we offer before they finish typing?

## 1. Watch the index change

Run these commands from the project root. This exercise uses a fresh in-memory index, so it works with the cluster stopped and leaves stored documents untouched.

```sh
.venv/bin/python -m nexus.lesson_trie
.venv/bin/python -m nexus.lesson_trie CAR -k 2
.venv/bin/python -m nexus.lesson_trie z
```

The first command traces ca with a maximum of three results. The second tries a longer prefix in capitals. The third checks a branch that does not exist. Here is the actual output of the first run. A star marks the end of a stored word. Read letters from the root to a star.

```text
A <- car card care
root
└─ c
   └─ a
      └─ r *
         ├─ d *
         └─ e *
suggest('ca', 3) = ['car', 'card', 'care']

B <- card cat
root
└─ c
   └─ a
      ├─ r *
      │  ├─ d *
      │  └─ e *
      └─ t *
suggest('ca', 3) = ['car', 'card', 'care']

A <- care
root
└─ c
   └─ a
      ├─ r
      │  ├─ d *
      │  └─ e *
      └─ t *
suggest('ca', 3) = ['card', 'care', 'cat']

B <- cat
root
└─ c
   └─ a
      ├─ r
      │  └─ e *
      └─ t *
suggest('ca', 3) = ['care', 'cat']
```

Watch the r in the third diagram. Its star disappears. Its children survive because card and care still need that path. The last diagram loses the d branch when B stops mentioning card.

## 2. Build one node

The next four snippets together form the complete [Trie class](nexus/index.py). Each letter labels an edge. Following the edge leads to another instance of the same class.

```python
class Trie:
    def __init__(self):
        self.children = {}
        self.terminal = False
```

* **self** is the node being initialized. A fresh dictionary for each node prevents unrelated branches from sharing children.
* **children** maps a next letter to its node. The root represents the empty prefix.
* **terminal** records whether the path so far is a word. A node can be terminal and still have children. For example, car is a complete word and a prefix of care.

## 3. Insert words and share their letters

```python
    def add(self, word):
        node = self
        for c in word:
            if c not in node.children:
                node.children[c] = Trie()
            node = node.children[c]
        node.terminal = True
```

Start at the root. For each character, allocate a child only if that edge is missing. Move into the child either way. Mark the final node after the loop. Inserting car creates c, a and r. Inserting card reuses all three and creates d. Repeating car changes no edges.

The previous implementation used this one line inside the loop.

```python
node = node.children.setdefault(c, Trie())
```

Python evaluates the arguments before entering setdefault. Even on a hit it constructs an empty node that the dictionary discards. The new membership check avoids that work. To reproduce the measurement, open the project interpreter with `.venv/bin/python` and paste this probe.

```python
from unittest.mock import patch
from nexus.index import Trie

root = Trie()
with patch("nexus.index.Trie", wraps=Trie) as constructor:
    for word in ("car", "card", "care", "cat", "car"):
        constructor.reset_mock()
        root.add(word)
        print(word, constructor.call_count, root.suggest("ca", 10))
```

The root is created before counting. The patch temporarily wraps the real constructor so it still makes actual nodes. Resetting the counter before each word preserves the existing tree. Exiting the with block restores the original name.

| Insert | Previous calls | Current calls | Suggestions after insertion in both runs |
|---|---:|---:|---|
| car | 3 | 3 | car |
| card | 4 | 1 | car, card |
| care | 4 | 1 | car, card, care |
| cat | 3 | 1 | car, card, care, cat |
| car again | 3 | 0 | car, card, care, cat |
| Total | 17 | 6 | |

Both trees retained six non-root nodes. The improvement removed eleven temporary constructions in this example. The experiment did not measure latency or peak memory.

## 4. Delete safely

```python
    def discard(self, word):
        node, path = self, []
        for c in word:
            path.append((node, c))
            node = node.children[c]
        node.terminal = False
        for parent, c in reversed(path):
            if node.terminal or node.children:
                break
            del parent.children[c]
            node = parent
```

1. Save each parent and outgoing character before descending. The path gives us a way back up without storing permanent parent pointers.
2. Clear the terminal flag at the destination. This alone removes car from suggestions.
3. Walk the saved pairs backwards. Stop when a remaining word ends here or a longer word still needs this node. Otherwise delete the unused edge and move up.
4. This internal method assumes the path exists. A missing edge would raise KeyError. The index calls it only when a known posting loses its final document.

Here is the part of Index.put that keeps the postings and trie in sync.

```python
    def put(self, key, counts):
        # Remove old contributions before replacing an existing ID.
        self.total -= self.length.get(key, 0)
        for term in self.forward.get(key, ()):
            posting = self.postings[term]
            del posting[key]
            if not posting:
                del self.postings[term]
                self.trie.discard(term)
        self.forward[key] = counts
        self.length[key] = sum(counts.values())
        self.total += self.length[key]
        self.vectors[key] = self.model.encode(counts)
        for term, tf in counts.items():
            if term not in self.postings:
                self.trie.add(term)
            self.postings[term][key] = tf
```

The forward map lists the old terms for an ID. Remove the ID from each posting. Only an empty posting makes the word disappear from the trie. Then rebuild that ID's counts, length, vector and postings. In the example, card survives A's replacement because B still mentions it. The word care appears before and after A's replacement. Internally put may remove and reinsert it while updating the document.

## 5. Find completions and stop at k

```python
    def suggest(self, prefix, k):
        node = self
        for c in prefix:
            if c not in node.children:
                return []
            node = node.children[c]
        stack, words = [(prefix, node)], []
        while stack and len(words) < k:
            word, node = stack.pop()
            if node.terminal:
                words.append(word)
            for c in sorted(node.children, reverse=True):
                stack.append((word + c, node.children[c]))
        return words
```

The first loop follows the prefix. A missing edge immediately returns an empty list. After ca we start the second phase at the a node. The stack holds pairs of partial words and their nodes. Python lists pop from the right by default. Pushing children in reverse order lets the alphabetically earliest child come off first.

Trace the second diagram with k = 3. The rightmost item is the next one visited.

| Pop | Stack after pushing children | Emitted so far |
|---|---|---|
| ca | cat, car | none |
| car | cat, care, card | car |
| card | cat, care | car, card |
| care | cat | car, card, care |

Stop here. The algorithm has enough words and never visits cat. It emits a complete prefix before its descendants. Ordering follows Python's string order, without popularity weighting or locale-specific collation.

**Cost.** Inserting and deleting a word of length L each take expected O(L) dictionary operations. Finding the node for a prefix of length P takes expected O(P). Completing the search also costs time for visited nodes, sorting child keys and building strings. A limit of k caps the answer count but can still require walking many intermediate nodes. Storage grows with distinct prefixes. Deletion temporarily remembers up to L parent edges.

## 6. Connect the trie to the distributed service

Each shard reads its own trie under the shard lock. The public coordinator requests suggestions from every shard, removes duplicates with a set, sorts, and slices to the requested limit. These are the two methods from [server.py](nexus/server.py).

```python
    def Prefix(self, q, ctx):
        with self.lock:
            return pb.Words(terms=self.index.trie.suggest(q.text.casefold(), q.k))
```

```python
    def Suggest(self, q, ctx):
        validate(ctx, q)
        groups = self.call(ctx, "Prefix", q, monotonic() + 3)
        return pb.Words(
            terms=sorted({t for group in groups for t in group.terms})[: q.k]
        )
```

For example, with k = 3 one shard returns car, card, care and another returns card, cart, cat. The combined answer is car, card, care. Local truncation is safe here. A word outside a shard's first k already has k distinct earlier words on that shard alone. This argument depends on every shard using the same ordering.

## 7. Read the complete visualization program

The file [nexus/lesson_trie.py](nexus/lesson_trie.py) prints the current tree directly from the in-memory index.

**Lines 1–8**  The module docstring supplies command help. argparse reads options and re checks a single word prefix. The imports reuse the actual shard index and its model.

```python
"""Visualize the live trie after each in-memory document update."""

import argparse
import re

from nexus.index import Index, prepare
from nexus.model import Model
```

**Lines 10–17**  Sort the edges for display. enumerate starts at one so the last position equals the number of edges. Pick the branch symbol, add a star for terminal nodes and recurse. Keep a vertical guide only when more siblings follow. An empty dictionary ends recursion naturally. This printer draws the whole tree even when the search stops early.

```python
def draw(node, indent=""):
    edges = sorted(node.children.items())
    for position, (letter, child) in enumerate(edges, start=1):
        last = position == len(edges)
        branch = "└─ " if last else "├─ "
        marker = " *" if child.terminal else ""
        print(f"{indent}{branch}{letter}{marker}")
        draw(child, indent + ("   " if last else "│  "))
```

**Lines 20–29**  The prefix and k default to ca and 3. The exercise accepts 1 through 100 results. Case folding matches the shard. This demo explicitly restricts input to one word of up to 128 characters.

```python
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prefix", nargs="?", default="ca")
    parser.add_argument("-k", type=int, default=3)
    args = parser.parse_args()
    if not 1 <= args.k <= 100:
        parser.error("k must be between 1 and 100")
    prefix = args.prefix.casefold()
    if not re.fullmatch(r"\w{1,128}", prefix):
        parser.error("use one word prefix")
```

**Lines 31–48**  Create a clean index. The list of updates allows repeated IDs. prepare counts terms and put replaces any earlier document. Draw the new structure and print the result of the real suggest method. The !r format shows quotes around the prefix. The main guard keeps imports free of demo output.

```python
    index = Index(Model("corpus.txt"))
    updates = [
        ("A", "car card care"),
        ("B", "card cat"),
        ("A", "care"),
        ("B", "cat"),
    ]
    for key, text in updates:
        index.put(key, prepare(text))
        print(f"\n{key} <- {text}")
        print("root")
        draw(index.trie)
        words = index.trie.suggest(prefix, args.k)
        print(f"suggest({prefix!r}, {args.k}) = {words}")


if __name__ == "__main__":
    main()
```

## 8. Verify the behavior

Run the focused tests, then all tests and the lint and formatting checks.

```sh
.venv/bin/python -m pytest -q tests/test_lesson_trie.py
make check
```

The [four tests](tests/test_lesson_trie.py) cover the construction count, deleting a word with descendants, comparing the trie against a simple sorted vocabulary and retaining a word while any document still references it. The vocabulary comparison intentionally includes repeats, accents, missing prefixes and an exact match. Seven prefixes and three values of k give 21 comparisons.

```python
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
```

## 9. Check your intuition

Predict the four outputs for the prefix car with k = 2. Does cat ever appear? Run the second command in section 1 to check.

<details>
<summary>Show the answer</summary>

The four lists are [car, card], [car, card], [card, care] and [care]. The path to cat branches at a. The prefix car has already chosen the r branch.

</details>

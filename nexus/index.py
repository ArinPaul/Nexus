"""One shard's in-memory search structures."""

import heapq
import math
from collections import Counter, defaultdict

from nexus import api_pb2 as pb
from nexus.model import tokenize
from nexus.vectors import Graph


class Trie:
    def __init__(self):
        self.children = {}
        self.terminal = False

    def add(self, word):
        node = self
        for c in word:
            if c not in node.children:
                node.children[c] = Trie()
            node = node.children[c]
        node.terminal = True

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


def prepare(text):
    terms = tokenize(text)
    if not terms or max(map(len, terms)) > 128:
        raise ValueError("expected words of 1 to 128 characters")
    return Counter(terms)


def query_vector(model, query, terms):
    if not query.semantic_weight:
        return None
    if hasattr(model, "query"):
        return model.query(query.text)
    return model.encode(terms)


def order(hit):
    return (-hit.score, hit.id)


class Index:
    def __init__(self, model, ann=False):
        self.graph = Graph(model.dim) if ann else None
        self.model = model
        self.postings = defaultdict(dict)
        self.forward = {}
        self.length = {}
        self.total = 0
        self.trie = Trie()
        self.vectors = {}

    def embed(self, counts, text=None):
        if hasattr(self.model, "encode_text"):
            if text is None:
                raise ValueError("transformers require original text")
            return self.model.encode_text(text)
        return self.model.encode(counts)

    def put(self, key, counts, text=None, vector=None):
        if vector is None:
            vector = self.embed(counts, text)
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
        self.vectors[key] = vector
        if self.graph is not None:
            self.graph.put(key, vector)
            if len(self.graph.keys) > 1.25 * len(self.vectors) + 64:
                rebuilt = Graph(self.model.dim)
                for doc_id, embedding in self.vectors.items():
                    rebuilt.put(doc_id, embedding)
                self.graph = rebuilt
        for term, tf in counts.items():
            if term not in self.postings:
                self.trie.add(term)
            self.postings[term][key] = tf

    def stats(self, text):
        return pb.Stats(
            count=len(self.length),
            tokens=self.total,
            df={t: len(self.postings.get(t, ())) for t in set(tokenize(text))},
            model=self.model.version,
        )

    def rank(self, q, stats):
        terms = prepare(q.text)
        return self.rank_prepared(q, stats, terms, query_vector(self.model, q, terms))

    def rank_prepared(self, q, stats, terms, vector):
        scores = defaultdict(float)
        avg = stats.tokens / max(stats.count, 1)
        k1, b = 1.2, 0.75
        for term in terms:
            df = stats.df[term]
            idf = math.log1p((stats.count - df + 0.5) / (df + 0.5))
            for key, tf in self.postings.get(term, {}).items():
                norm = 1 - b + b * self.length[key] / avg
                scores[key] += idf * tf * (1 + k1) / (tf + k1 * norm)

        weight = q.semantic_weight
        # A semantic match may have no lexical overlap.
        candidates = self.vectors if weight else scores
        if weight and self.graph is not None:
            neighbors = self.graph.candidates(vector, max(64, 4 * q.k))
            candidates = set(neighbors).union(scores)

        def ranked_keys():
            for key in candidates:
                lexical = scores.get(key, 0.0)
                cosine = float(vector @ self.vectors[key]) if weight else 0.0
                score = lexical
                if weight:
                    score = (1 - weight) * lexical / (1 + lexical) + weight * max(
                        0, cosine
                    )
                if score > 1e-10:
                    yield -score, key, lexical, cosine

        # Unique IDs break ties. Build protobuf messages only for winners.
        return [
            pb.Hit(id=key, score=-negative, bm25=lexical, cosine=cosine)
            for negative, key, lexical, cosine in heapq.nsmallest(q.k, ranked_keys())
        ]

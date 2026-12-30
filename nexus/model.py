"""Learn a common latent space from one training document per line."""

import hashlib
import re
from collections import Counter
from pathlib import Path

import numpy as np


def tokenize(text):
    return re.findall(r"\w+", text.casefold())


class Model:
    def __init__(self, path):
        raw = Path(path).read_bytes()
        self.version = hashlib.sha256(raw).hexdigest()
        rows = [Counter(tokenize(line)) for line in raw.decode().splitlines()]
        words = sorted(set().union(*rows))
        if not words:
            raise ValueError("empty training vocabulary")
        # Dense SVD is intended for small training sets.
        if len(rows) * len(words) > 5_000_000:
            raise ValueError("training matrix too large")
        matrix = np.array([[row[w] for w in words] for row in rows], dtype=float)
        idf = 1 + np.log((1 + len(rows)) / (1 + (matrix > 0).sum(axis=0)))
        _, _, vt = np.linalg.svd(matrix * idf, full_matrices=False)
        self.basis = dict(zip(words, vt[:3].T * idf[:, None]))
        self.dim = min(3, len(vt))

    def encode(self, terms):
        vector = np.zeros(self.dim)
        for word, count in Counter(terms).items():
            if word in self.basis:
                vector += count * self.basis[word]
        return vector / (np.linalg.norm(vector) or 1)

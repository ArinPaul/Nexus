"""Export only built-in sample data from a fresh Docker instance."""

import base64
import json
import sysconfig
from collections import Counter
from pathlib import Path

import numpy as np

from dashboard.public import PublicDemo
from nexus.managed import owner
from nexus.model import tokenize


def encode(matrix):
    values = np.stack(matrix)
    scale = np.maximum(abs(values).max(axis=1, keepdims=True), 1e-9)
    return base64.b64encode(np.rint(values * 127 / scale).astype(np.int8)).decode()


def export():
    with PublicDemo(vectors=True) as demo:
        state = demo.state()
        docs = [
            {"id": key, "text": text, "group": owner(key, ("east", "west"))}
            for key, text in demo.collection.items()
        ]
        vocabulary = Counter(word for doc in docs for word in tokenize(doc["text"]))
        terms = list(
            dict.fromkeys(
                [
                    "automobile",
                    "parse a url",
                    "compress a file",
                    "read csv",
                    "flat tire",
                    "bike",
                    "vehicle",
                    "cars",
                    "car",
                    "puncture",
                    "repair a bicycle puncture by replacing the inner tube.",
                    "how to open a file",
                    "database",
                    "logging",
                    "search engine",
                    "programming",
                    "automotive",
                    "travel",
                    "transportation",
                    "bicycle",
                    "road",
                    "driver",
                    "transport",
                    "python",
                    "search",
                    "index",
                    "engine",
                    "software",
                    "retrieval",
                ]
                + [word for word, _ in vocabulary.most_common(4096)]
            )
        )
        return {
            "snapshot": {
                k: state[k] for k in ("replicas", "counters", "epoch", "generation")
            },
            "catalog": docs,
            "trace": json.loads(Path("data/trace.json").read_text()),
            "terms": terms,
            "queries": encode([demo.encoder.encode_text(t) for t in terms]),
            "vectors": encode(np.load("data/vectors.npy", allow_pickle=False)),
            "license": (Path(sysconfig.get_path("stdlib")) / "LICENSE.txt").read_text(),
        }


if __name__ == "__main__":
    print(json.dumps(export()))

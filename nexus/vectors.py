"""Optional MiniLM encoder and replaceable HNSW candidates."""

import hashlib
import os
import subprocess
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

REVISION = "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
FILES = {
    "tokenizer.json": "be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037",
    "onnx/model.onnx": "6fd5d72fe4589f189f8ebc006442dbb529bb7ce38f8082112682524616046452",
}


def verified(path, expected):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == expected


def fetch(folder):
    folder.mkdir(exist_ok=True, parents=True)
    for name, digest in FILES.items():
        dest = folder / Path(name).name
        if dest.exists() and verified(dest, digest):
            continue
        url = f"https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/resolve/{REVISION}/{name}"
        with TemporaryDirectory(dir=folder) as tmp:
            staged = Path(tmp) / dest.name
            subprocess.run(
                ["curl", "-fsSL", "--retry", "2", url, "-o", str(staged)], check=True
            )
            if not verified(staged, digest):
                raise ValueError(f"bad digest for {name}")
            # Publish verified bytes without exposing partial downloads.
            os.replace(staged, dest)


class MiniLM:
    version = "minilm-mean-256:" + REVISION
    dim = 384

    def __init__(self, folder):
        import onnxruntime as ort
        from tokenizers import Tokenizer, Truncation

        for name, digest in FILES.items():
            if not verified(Path(folder) / Path(name).name, digest):
                raise ValueError(f"bad digest for {name}")
        self.tokenizer = Tokenizer.from_file(str(Path(folder) / "tokenizer.json"))
        self.tokenizer.truncation = Truncation(max_length=256)
        self.tokenizer.padding = None
        self.tokenizer = self.tokenizer.compile()
        options = ort.SessionOptions()
        options.intra_op_num_threads = 1
        self.session = ort.InferenceSession(
            str(Path(folder) / "model.onnx"),
            options,
            providers=["CPUExecutionProvider"],
        )
        self.query = lru_cache(maxsize=256)(self.encode_text)

    def encode_text(self, text):
        encoded = self.tokenizer.encode(text)
        fields = {
            "input_ids": encoded.ids,
            "attention_mask": encoded.attention_mask,
            "token_type_ids": encoded.type_ids,
        }
        inputs = {
            i.name: np.asarray([fields[i.name]], dtype=np.int64)
            for i in self.session.get_inputs()
        }
        hidden = self.session.run(None, inputs)[0][0]
        vector = hidden[np.asarray(encoded.attention_mask, dtype=bool)].mean(axis=0)
        return vector / (np.linalg.norm(vector) or 1)


class Graph:
    """FAISS row numbers are append-only. Track the current row for each ID."""

    def __init__(self, dim):
        import faiss

        self.graph = faiss.IndexHNSWFlat(dim, 24, faiss.METRIC_INNER_PRODUCT)
        self.graph.hnsw.efSearch = 384
        self.keys = []
        self.latest = {}

    def put(self, key, vector):
        self.graph.add(np.asarray([vector], dtype="float32"))
        self.latest[key] = len(self.keys)
        self.keys.append(key)

    def candidates(self, vector, limit):
        stale = len(self.keys) - len(self.latest)
        size = min(len(self.keys), limit + stale)
        if not size or not vector.any():
            return []
        _, rows = self.graph.search(np.asarray([vector], dtype="float32"), size)
        return [
            self.keys[i] for i in rows[0] if i >= 0 and self.latest[self.keys[i]] == i
        ][:limit]


if __name__ == "__main__":
    fetch(Path("data/minilm"))

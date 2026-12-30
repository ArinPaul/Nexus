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

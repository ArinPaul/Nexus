"""Visualize the live trie after each in-memory document update."""

import argparse
import re

from nexus.index import Index, prepare
from nexus.model import Model


def draw(node, indent=""):
    edges = sorted(node.children.items())
    for position, (letter, child) in enumerate(edges, start=1):
        last = position == len(edges)
        branch = "└─ " if last else "├─ "
        marker = " *" if child.terminal else ""
        print(f"{indent}{branch}{letter}{marker}")
        draw(child, indent + ("   " if last else "│  "))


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

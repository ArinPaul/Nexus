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

"""Compute binary recall and normalized discounted cumulative gain at k."""

import math


def metrics(ids, relevant, k):
    discounts = [1 / math.log2(i + 2) for i in range(k)]
    found = [i for i, key in enumerate(ids[:k]) if key in relevant]
    recall = len(found) / len(relevant)
    dcg = sum(discounts[i] for i in found)
    ideal = sum(discounts[: len(relevant)])
    return recall, dcg / ideal

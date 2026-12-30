"""Cross-topic relevance checks using MiniLM and HNSW on a small labeled set."""

from nexus import api_pb2 as pb
from nexus.index import Index, prepare
from nexus.vectors import MiniLM

CASES = [
    (
        "How do I fix a flat tire?",
        "Repair a punctured bicycle wheel and replace its inner tube.",
    ),
    ("Where can I borrow books?", "The public library lends novels to residents."),
    ("I forgot my password", "Recover access to your account using a reset link."),
    ("When does the train leave?", "Railway departure schedules and platform numbers."),
    ("How do I grow tomatoes?", "Planting vegetables in a sunny garden."),
    (
        "The laptop has no charge",
        "Troubleshooting a notebook battery and power adapter.",
    ),
    ("Cancel a flight", "Airline ticket refunds for passengers who cannot travel."),
    (
        "What will the weather be?",
        "Rainfall and temperature forecast for the coming week.",
    ),
    ("Take a photograph", "Camera settings for a sharp portrait."),
    ("I need a place to sleep", "Book a room at a hotel for tonight."),
]


def evaluate(folder="data/minilm"):
    model = MiniLM(folder)
    index = Index(model, ann=True)
    for i, (_, text) in enumerate(CASES):
        index.put(str(i), prepare(text), text)
    results = {}
    for weight in (0, 0.6, 1):
        correct = 0
        for i, (query, _) in enumerate(CASES):
            hits = index.rank(
                pb.Query(text=query, k=1, semantic_weight=weight), index.stats(query)
            )
            correct += int(bool(hits) and hits[0].id == str(i))
        results[weight] = correct
        print(f"weight={weight} top-1={correct}/{len(CASES)}")
    return results


if __name__ == "__main__":
    evaluate()

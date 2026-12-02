import argparse
import json
from pathlib import Path
from statistics import median
from time import monotonic

from knowledge.config import settings
from knowledge.contracts import SearchRulesRequest
from knowledge.db import SessionLocal
from knowledge.embeddings import MODEL_ID, embed_text, embedding_enabled
from knowledge.search import search_rules, vector_ready


def evaluate(cases: list[dict]) -> dict:
    results = {}
    with SessionLocal() as session:
        ready = bool(embedding_enabled() and vector_ready(session)
                     and embed_text("Проверка модели эмбеддингов", query=True) is not None)
        for mode in ("lexical", "semantic", "hybrid"):
            if mode != "lexical" and not ready:
                results[mode] = {"status": "unavailable"}
                continue
            settings.search_mode = mode
            first = top_three = correct_abstention = positive = negative = 0
            durations = []
            for case in cases:
                start = monotonic()
                response = search_rules(session, SearchRulesRequest(query=case["query"], limit=3))
                durations.append(round((monotonic() - start) * 1000, 3))
                ids = [row.rule_id for row in response.rules]
                expected = case["rule_id"]
                if expected:
                    positive += 1
                    first += bool(ids and ids[0] == expected)
                    top_three += expected in ids
                else:
                    negative += 1
                    correct_abstention += not ids
            results[mode] = {
                "status": "measured",
                "positives": positive,
                "negatives": negative,
                "top_1": first / positive,
                "top_3": top_three / positive,
                "correct_abstention": correct_abstention / negative,
                "median_ms": median(durations),
            }
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--split", choices=("development", "acceptance"), default="acceptance")
    args = parser.parse_args()
    fixture = Path(__file__).resolve().parents[2] / "data/retrieval_acceptance.json"
    results = evaluate(json.loads(fixture.read_text(encoding="utf-8"))[args.split])
    print(json.dumps({"split": args.split, "embedding": MODEL_ID, "results": results}, indent=2))

"""Versioned local retrieval evaluation. Run with python -m eval.rag."""
import argparse
import csv
import json
from math import ceil, log2
from pathlib import Path
import platform
from statistics import mean
from time import perf_counter

from agent.rag.knowledge_base import KnowledgeBase
from agent.rag.vector_index import faiss_module


def percentile(values, q):
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[max(0, ceil(len(values) * q) - 1)], 4)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--k", type=int, default=5)
    parser.add_argument("--embedding-label")
    parser.add_argument("--reranker-label")
    parser.add_argument("--golden", type=Path, default=Path(__file__).with_name("golden.v1.json"))
    args = parser.parse_args()
    faiss = faiss_module()
    if faiss:
        faiss.omp_set_num_threads(1)
    kb = KnowledgeBase(enable_dense=True)
    gold = json.loads(args.golden.read_text("utf-8"))
    args.output.mkdir(parents=True, exist_ok=True)
    modes = ("bm25", "dense", "hybrid", "hybrid_rerank")
    report = {"golden": gold["version"], "queries": len(gold["queries"]), "k": args.k,
              "index": kb.fingerprint, "chunks": len(kb.chunks), "faiss": faiss.__version__ if faiss else None,
              "vector_index": "faiss" if faiss else "numpy",
              "environment": platform.platform(), "python": platform.python_version(),
              "embedding": kb.embedder.backend, "embedding_label": args.embedding_label,
              "reranker_label": args.reranker_label, "modes": {}}
    rows = []
    for mode in modes:
        if mode == "hybrid_rerank" and kb.reranker is None:
            report["modes"][mode] = {"status": "not_verified", "reason": "no local reranker weights"}
            continue
        kb.search("资源化", args.k, mode=mode)
        measured = []
        for entry in gold["queries"]:
            targets = [{chunk.chunk_id for chunk in kb.chunks if chunk.doc_id == label["doc_id"]
                        and label["passage_anchor"] in " ".join(chunk.text.split())}
                       for label in entry["relevant"]]
            if any(not target for target in targets):
                raise ValueError(f"Unresolved annotation {entry['id']}: {entry['relevant']}")
            start = perf_counter()
            hits = kb.search(entry["query"], args.k, mode=mode)
            elapsed = (perf_counter() - start) * 1000
            ids = [chunk.chunk_id for chunk in hits]
            found = set()
            ranking = []
            for chunk_id in ids:
                matched = {j for j, target in enumerate(targets) if chunk_id in target}
                hit = bool(matched - found)
                found |= matched
                ranking.append(hit)
            expected = len(targets)
            ideal = sum(1 / log2(i + 2) for i in range(min(expected, args.k)))
            row = {"mode": mode, "id": entry["id"], "category": entry["category"], "query": entry["query"],
                   "expected": entry["relevant"], "retrieved": ids, "ms": round(elapsed, 4),
                   "recall": len(found) / expected if expected else None,
                   "mrr": next((1 / (i + 1) for i, hit in enumerate(ranking) if hit), 0) if expected else None,
                   "ndcg": sum(hit / log2(i + 2) for i, hit in enumerate(ranking)) / ideal if ideal else None,
                   "citations_correct": sum(any(chunk_id in target for target in targets) for chunk_id in ids),
                   "citation_count": len(ids), "abstained": not ids}
            measured.append(row)
        rows += measured
        with_answer = [row for row in measured if row["recall"] is not None]
        without = [row for row in measured if row["recall"] is None]
        report["modes"][mode] = {
            "status": "measured", **{field: mean(row[field] for row in with_answer)
                                    for field in ("recall", "mrr", "ndcg")},
            "p50_ms": percentile([row["ms"] for row in measured], .50),
            "p95_ms": percentile([row["ms"] for row in measured], .95),
            "citation_precision": sum(row["citations_correct"] for row in measured) /
                                  max(1, sum(row["citation_count"] for row in measured)),
            "no_answer_accuracy": mean(row["abstained"] for row in without),
            "failed": [row["id"] for row in measured if (row["recall"] is None and not row["abstained"])
                       or (row["recall"] is not None and row["recall"] < 1)],
        }
    if kb.embedder.is_fallback:
        report["real_semantic"] = {"status": "not_verified", "reason": "hash embeddings in this run"}
    for name, data in (("metrics.json", report), ("queries.json", rows)):
        (args.output / name).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf-8")
    with (args.output / "queries.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        csv_writer = csv.DictWriter(stream, rows[0].keys())
        csv_writer.writeheader()
        csv_writer.writerows({k: json.dumps(v, ensure_ascii=False) if isinstance(v, list) else v
                              for k, v in row.items()} for row in rows)


if __name__ == "__main__":
    main()

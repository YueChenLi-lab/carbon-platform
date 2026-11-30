"""Fixed fixture comparison for graph topology, routing behavior and memory."""
import argparse
import asyncio
from dataclasses import asdict
import json
import os
from pathlib import Path
from statistics import mean
import tempfile
from time import perf_counter

import psutil

from eval.rag import percentile

TASKS = [
    ("comprehensive", "请综合分析100吨混凝土资源化、碳减排、市场、政策补贴及 ESG。", "waste_classification"),
    ("material", "混凝土块制成粗骨料的演示转化率是多少？", "waste_classification"),
    ("carbon", "1 tCO2e 可以换多少绿色积分？", "carbon_accounting"),
    ("policy", "政府投资项目再生产品优先采购有哪些政策？", "policy"),
    ("esg", "GRI 306 披露的是哪个 ESG 专项？", "esg_sdg"),
    ("abstain", "月球背面温度是多少？", None),
]


async def measure(repeats, mode):
    from agent.agents.evidence import INSUFFICIENT, citations
    from agent.graph.workflow import NODES, get_graph, run_workflow
    from agent.memory.context import compose, estimated_tokens
    from agent.memory.store import MemoryStore
    from agent.rag.knowledge_base import KnowledgeBase
    from agent.runtime import Run, current_run, run_blocking
    from agent.tools.db_tools import DB_PATH

    process = psutil.Process()
    await run_blocking(KnowledgeBase.instance)
    results = {"experiment": mode, "pricing": "provider usage × configured rate" if mode == "live"
               else "not_applicable_stub", "task_version": "workflow-fixture-v1"}

    async def sample(task, serial=False):
        task_id, prompt, expected = task
        first = []
        start = perf_counter()
        cpu = process.cpu_times()
        def event(*_):
            if not first:
                first.append((perf_counter() - start) * 1000)
        run = Run("benchmark", task_id, event, allow_remote=mode == "live")
        token = current_run.set(run)
        try:
            state = await run_workflow("eval", prompt, serial=serial)
        finally:
            current_run.reset(token)
        model = [span for span in run.spans if span["kind"] == "model"]
        chunks = citations(state)
        report = state.get("final_report", "")
        return {"id": task_id, "elapsed_ms": (perf_counter() - start) * 1000,
                "first_graph_event_ms": first[0], "completed": bool(report),
                "partial": bool(state.get("errors")), "errors": state.get("errors", []),
                "passes_fixture": bool(report and (any(item["doc_id"] == expected for item in chunks)
                                   if expected else INSUFFICIENT in report)),
                "document_citations_matching": sum(item["doc_id"] == expected for item in chunks),
                "citations": len(chunks), "calls": run.calls,
                "input_tokens": sum(item.get("input_tokens") or 0 for item in model),
                "output_tokens": sum(item.get("output_tokens") or 0 for item in model),
                "cached_tokens": (sum(item["cached_tokens"] or 0 for item in model)
                                  if any(item["cached_tokens"] is not None for item in model) else None),
                "known_estimated_usd": (sum(item["estimated_usd"] or 0 for item in model)
                                        if any(item["estimated_usd"] is not None for item in model) else None),
                "model_rows": model,
                "cpu_ms": (sum(process.cpu_times()[:2]) - sum(cpu[:2])) * 1000,
                "rss_mib_sample": process.memory_info().rss / 2**20}

    def aggregate(rows):
        return {"n": len(rows), "wall_p50_ms": percentile([r["elapsed_ms"] for r in rows], .5),
                "wall_p95_ms": percentile([r["elapsed_ms"] for r in rows], .95),
                "first_graph_event_p50_ms": percentile([r["first_graph_event_ms"] for r in rows], .5),
                "first_graph_event_p95_ms": percentile([r["first_graph_event_ms"] for r in rows], .95),
                "completion_rate": mean(r["completed"] for r in rows),
                "partial_rate": mean(r["partial"] for r in rows),
                "fixture_pass_rate": mean(r["passes_fixture"] for r in rows),
                "document_citation_match": sum(r["document_citations_matching"] for r in rows)
                                           / max(1, sum(r["citations"] for r in rows)),
                "calls": sum(r["calls"] for r in rows), "input_tokens": sum(r["input_tokens"] for r in rows),
                "output_tokens": sum(r["output_tokens"] for r in rows),
                "known_estimated_usd": (sum(r["known_estimated_usd"] or 0 for r in rows)
                                        if any(r["known_estimated_usd"] is not None for r in rows) else None),
                "cpu_ms_mean": mean(r["cpu_ms"] for r in rows), "rss_mib_max_sample": max(r["rss_mib_sample"] for r in rows),
                "items": rows}

    if mode == "stub":
        originals = dict(NODES)

        def with_delay(operation):
            async def run(state):
                await asyncio.sleep(.035)
                return await operation(state)
            return run
        NODES.update({name: with_delay(operation) for name, operation in originals.items()})
        get_graph.cache_clear()
        try:
            await sample(TASKS[0], True)
            await sample(TASKS[0], False)
            serial_rows, parallel_rows = [], []
            for index in range(repeats):
                groups = [(True, serial_rows), (False, parallel_rows)]
                for serial, rows in groups[::1 if index % 2 == 0 else -1]:
                    rows.append(await sample(TASKS[0], serial))
            results["topology_simulation"] = {"node_delay_ms": 35, "serial": aggregate(serial_rows),
                                             "parallel": aggregate(parallel_rows)}
        finally:
            NODES.update(originals)
            get_graph.cache_clear()

    results["routing"] = {}
    for policy in ("all_high", "mixed"):
        os.environ["AGENT_MODEL_POLICY"] = policy
        results["routing"][policy] = aggregate([await sample(task) for task in TASKS])

    store = MemoryStore(DB_PATH)
    for scope, qty in (("a", 120), ("b", 480)):
        store.set_fact(scope, "混凝土吨数", str(qty), 0, 4)
        entries = [(f"用户: {text}", "chat") for text in
                   ["混凝土破碎筛分" if scope == "a" else "上海政府采购",
                    *("非相关长文本" * 160 for _ in range(8))]]
        lease, _ = store.claim(scope, "seed", "seed", 60)
        store.complete(scope, "seed", lease, {}, entries)
    memory_tasks = [("a", "混凝土破碎筛分", True, "120"), ("b", "混凝土破碎筛分", False, "480"),
                    ("b", "上海政府采购", True, "480"), ("a", "上海政府采购", False, "120")]
    expected_recall, retention, isolation, estimates = [], [], [], []
    for scope, query, expected, qty in memory_tasks:
        context = compose(store, scope, "这个项目")
        hits = store.recall(scope, query, exclude_recent=4)
        expected_recall.append(bool(hits) == expected and all(query in item["content"] for item in hits))
        retention.append(f"混凝土吨数 = {qty}" in context)
        isolation.append(("480" if qty == "120" else "120") not in context)
        estimates.append(estimated_tokens(context))
    results["memory"] = {"samples": len(memory_tasks), "recall_accuracy": mean(expected_recall),
                         "key_fact_retention": mean(retention), "scope_isolation": mean(isolation),
                         "estimated_context_tokens": estimates}
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=20)
    parser.add_argument("--live", action="store_true", help="Explicitly allow real calls for public fixture prompts")
    args = parser.parse_args()
    mode = "live" if args.live else "stub"
    if args.live and os.getenv("AGENT_LLM_MODE") != "live":
        parser.error("--live also requires AGENT_LLM_MODE=live and configured credentials and limits")
    if not 1 <= args.repeats <= 200:
        parser.error("--repeats must be in 1..200")
    os.environ.update(AGENT_LLM_MODE=mode, AGENT_STUB_DELAY=".025", OMP_NUM_THREADS="1")
    if not args.live:
        for name in ("AGENT_HIGH_MODEL", "AGENT_SMALL_MODEL", "AGENT_BACKUP_MODEL", "DEEPSEEK_MODEL",
                     "RAG_EMBEDDING_PATH", "RAG_RERANKER_PATH", "RAG_MODE", "RAG_DENSE"):
            os.environ.pop(name, None)
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["CARBON_DB_PATH"] = str(Path(tmp) / "fixture.db")
        from backend.app import init_db
        init_db()
        report = asyncio.run(measure(args.repeats, mode))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", "utf-8")


if __name__ == "__main__":
    main()

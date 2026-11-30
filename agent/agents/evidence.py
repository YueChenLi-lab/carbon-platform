"""Shared retrieval and citation policy for domain nodes."""
from agent.rag.knowledge_base import KnowledgeBase
from agent.runtime import current_run, run_blocking

INSUFFICIENT = "现有知识库证据不足，无法可靠回答。"
DEMO = "碳估算和积分采用演示规则。政策资料为待核实的摘要，正式决策应查阅官方原文。"


def citations(state):
    unique = {item["chunk_id"]: item for item in state.get("evidence", [])}
    return sorted(unique.values(), key=lambda item: item["category"])


async def retrieve(state, category):
    query = state["retrieval_query"]
    chunks = await run_blocking(lambda: KnowledgeBase.instance().search(query, category=category))
    run = current_run.get()
    if run:
        run.emit("evidence", {"category": category, "count": len(chunks),
                              "sources": sorted({c.doc_id for c in chunks})})
    return [chunk.citation() for chunk in chunks]


def evidence_text(items, limit=2):
    return "\n".join(f'[{item["chunk_id"]}] {item["text"]}' for item in items[:limit]) or INSUFFICIENT

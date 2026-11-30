import asyncio
import json
import time

import httpx
from pydantic import BaseModel
import pytest

from agent.agents.material_agent import material_facts
from agent.llm import service
from agent.memory.context import compose, estimated_tokens
from agent.memory.store import MemoryStore, StoreError
from agent.rag.knowledge_base import KnowledgeBase, _chunk_markdown, tokens
from agent.runtime import Run, current_run


def test_local_index_and_chunk_metadata(tmp_path):
    md = tmp_path / "example.md"
    md.write_text("# 标题\n\n## 分段\n" + "".join(f"第{i}段混凝土回收与拆解。\n\n" for i in range(25)), "utf-8")
    chunks = _chunk_markdown(md.read_text("utf-8"), md.name, "general", 75, 9)
    assert len(chunks) > 1
    assert all(chunk.section == "分段" and len(chunk.text) <= 75 for chunk in chunks)
    assert len({chunk.chunk_id for chunk in chunks}) == len(chunks)
    assert tokens("混凝土 GB/T 25177，0.025") == ["混凝", "凝土", "gb", "t", "25177", "0.025"]
    kb = KnowledgeBase(tmp_path)
    assert kb.search("混凝土", mode="hybrid")
    assert not kb.search("混凝土", mode="hybrid", public_only=True)
    assert not kb.search("", mode="bm25")
    with pytest.raises(RuntimeError):
        kb.search("混凝土", mode="hybrid_rerank")


def test_carbon_inputs_require_an_unambiguous_concrete_quantity():
    assert material_facts("100 吨混凝土如何回收？") == ("混凝土", 100, True)
    assert material_facts("10吨砖瓦与混凝土，合计20吨")[2] is False
    assert material_facts("建渣共100吨，包含混凝土")[2] is False
    assert material_facts("100吨混凝土和砖瓦")[2] is False


def test_store_recovery_and_scope(tmp_path, monkeypatch):
    store = MemoryStore(tmp_path / "a.db")
    lease, _ = store.claim("a", "run", "a", 60)
    with pytest.raises(StoreError, match="request_in_progress"):
        store.claim("a", "run", "a", 60)
    with store.connection() as conn:
        conn.execute("UPDATE agent_runs SET expires=0")
    takeover, _ = store.claim("a", "run", "b", 60)
    with pytest.raises(StoreError, match="lease_lost"):
        store.complete("a", "run", lease, {}, [("invalid", "chat")])
    store.complete("a", "run", takeover, {"ok": True}, [("用户: 混凝土回收", "chat")])
    assert store.claim("a", "run", "b", 60) == (None, {"ok": True})
    assert store.history("b") == []
    assert len(store.history("a")) == 1
    assert store.set_fact("a", "混凝土吨数", "90", 0, 1) == 1
    assert store.set_fact("a", "混凝土吨数", "90", 1, 1) == 1
    with store.connection() as conn:
        conn.execute("UPDATE agent_facts SET expires=0")
        original = int(time.time())
        for i in range(12):
            conn.execute("INSERT INTO memory_store(session_id,content,kind,created_at) VALUES(?,?,?,?)",
                         ("a", "用户: " + ("混凝土破碎筛分" if i == 2 else "巧克力" * 120), "chat", original))
        conn.execute("UPDATE memory_store SET created_at=0 WHERE content LIKE '%回收%'")
    assert not store.facts("a")
    hits = store.recall("a", "混凝土破碎筛分", exclude_recent=4)
    assert [item["content"] for item in hits] == ["用户: 混凝土破碎筛分"]
    assert not store.recall("b", "混凝土破碎筛分", exclude_recent=4)
    current = store.set_fact("a", "混凝土吨数", "120", 1, 30)
    assert current == 2
    monkeypatch.setenv("AGENT_MEMORY_TOKEN_BUDGET", "160")
    context = compose(store, "a", "混凝土破碎筛分")
    assert estimated_tokens(context) <= 160 and "v2：混凝土吨数 = 120" in context
    assert "混凝土吨数" not in compose(store, "b", "混凝土破碎筛分")


def test_model_provider_adapter_without_network(monkeypatch):
    class Output(BaseModel):
        label: str

    calls = []
    responses = iter([
        (503, {}),
        (200, {"choices": [{"message":{"content":"{}"}}]}),
        (200, {"choices": [{"message":{"content":'{"label":"ok"}'}}],
               "usage": {"prompt_tokens": 100, "completion_tokens": 25, "prompt_cache_hit_tokens": 80}}),
    ])
    async def handler(request):
        calls.append(json.loads(request.content))
        status, payload = next(responses)
        return httpx.Response(status, json=payload)
    original = httpx.AsyncClient
    monkeypatch.setattr(service.httpx, "AsyncClient", lambda **kwargs: original(
        **kwargs, transport=httpx.MockTransport(handler)))
    rate = {"as_of": "2026-11-30", "input_per_million": 2, "output_per_million": 4,
            "cached_per_million": 1}
    for key, value in {
        "AGENT_LLM_MODE": "live", "AGENT_HIGH_MODEL":"test-high", "AGENT_SMALL_MODEL":"test-small",
        "AGENT_BACKUP_MODEL":"test-backup", "DEEPSEEK_API_KEY": "synthetic-key",
        "AGENT_LIVE_PROCESS_CALLS":"3", "AGENT_LIVE_PROCESS_USD":"1", "AGENT_LIVE_REQUEST_USD":"1",
        "AGENT_RATES_JSON":json.dumps({"test-small":rate, "test-backup":rate}),
    }.items():
        monkeypatch.setenv(key, value)
    model = service.LLMService()
    async def run():
        trace = Run("trace", "request", allow_remote=True)
        token = current_run.set(trace)
        try:
            output = await model.structured("rewrite", "system", {"input": "public"}, Output, lambda: {})
            assert output.label == "ok"
            with pytest.raises(service.LLMServiceError, match="live_budget_exhausted"):
                await model.structured("rewrite", "system", {}, Output, lambda: {})
        finally:
            current_run.reset(token)
        assert [span["category"] for span in trace.spans if span["kind"] == "model"] == ["provider_transient", "invalid_model_response", None]
        succeeded = next(span for span in trace.spans if span.get("status") == "ok")
        assert succeeded["model"] == "test-backup" and succeeded["cached_tokens"] == 80
        assert succeeded["estimated_usd"] == pytest.approx(.00022)
        assert "synthetic-key" not in repr(trace.spans)
        assert all(item["messages"][0]["content"] == "system" for item in calls)
    asyncio.run(run())

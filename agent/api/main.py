"""Async Gateway. The same execution path powers JSON and SSE."""
import asyncio
from contextlib import asynccontextmanager, suppress
from hashlib import sha256
from hmac import compare_digest
import json
import os
from time import perf_counter
from uuid import uuid4

from anyio import CancelScope
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse

from agent.agents.evidence import DEMO, INSUFFICIENT, citations
from agent.agents.report_agent import offline_digest
from agent.api.schemas import ChatRequest, FactRequest, ProjectAnalysisRequest, ReportRequest, SessionId
from agent.graph.workflow import run_workflow
from agent.memory.context import compose, estimated_tokens
from agent.memory.store import MemoryStore, StoreError
from agent.rag.knowledge_base import KnowledgeBase
from agent.rag.vector_index import NumpyIndex
from agent.runtime import Run, current_run, run_blocking
from agent.tools.db_tools import find_project

REQUESTS = {"chat": ChatRequest, "report": ReportRequest, "project-analysis": ProjectAnalysisRequest}


@asynccontextmanager
async def lifespan(app):
    app.state.memory = await run_blocking(MemoryStore)
    app.state.kb = await run_blocking(KnowledgeBase.instance)
    app.state.slots = asyncio.Semaphore(int(os.getenv("AGENT_REQUEST_CONCURRENCY", "4")))
    yield


app = FastAPI(title="碳循景 Agent Gateway", version="2.0.0", lifespan=lifespan)


@app.exception_handler(RequestValidationError)
async def invalid_request(_request, _error):
    return JSONResponse(status_code=422, content={"detail": "invalid_request"})


@app.exception_handler(StoreError)
async def invalid_store(_request, error):
    return JSONResponse(status_code=409, content={"detail": error.category})


def scope(request, session):
    # Optional operator-managed bearer credentials. Never trust a client user-id header.
    raw = os.getenv("AGENT_USERS_JSON", "")
    if not raw:
        return session
    scheme, _, credential = request.headers.get("Authorization", "").partition(" ")
    if scheme.casefold() != "bearer":
        raise HTTPException(401, "authentication_required")
    for user, secret in json.loads(raw).items():
        if secret and compare_digest(credential.encode(), secret.encode()):
            return "@user:" + sha256(json.dumps([user, session]).encode()).hexdigest()
    raise HTTPException(401, "authentication_required")


def _request_key(req, request):
    value = request.headers.get("Idempotency-Key")
    if value and (len(value) > 100 or not value.isascii() or
                  any(not (c.isalnum() or c in "_.-") for c in value)):
        raise HTTPException(422, "invalid_idempotency_key")
    if value and req.request_id and value != req.request_id:
        raise HTTPException(422, "request_id_mismatch")
    return value or req.request_id or uuid4().hex


async def execute(request, action, req, run):
    memory = request.app.state.memory
    key = run.request_id
    user_scope = scope(request, req.session_id)
    digest = sha256(json.dumps([action, req.model_dump(exclude={"request_id"})], sort_keys=True).encode()).hexdigest()
    deadline = float(os.getenv("AGENT_TASK_TIMEOUT", "24"))
    lease = None
    completed = False
    context = current_run.set(run)
    try:
        async with asyncio.timeout(deadline):
            async with request.app.state.slots:
                # Let a short SQLite claim finish before propagating cancellation.
                claim = asyncio.create_task(run_blocking(memory.claim, user_scope, key, digest, deadline + 10))
                try:
                    lease, replay = await asyncio.shield(claim)
                except asyncio.CancelledError:
                    lease, _ = await claim
                    raise
                if replay is not None:
                    return {**replay, "trace_id": run.trace_id, "replayed": True}
                project = None
                if action == "project-analysis":
                    project = await run_blocking(find_project, req.project_id, req.project_name)
                    if not project:
                        raise HTTPException(404, "project_not_found")
                    text = req.question or (f"请综合分析项目「{project['name']}」的资源化、碳减排和 ESG。"
                                            f"平台记录已处理固废 {project['waste_amount']} 吨。")
                else:
                    text = req.message
                run.emit("tool", {"name": "memory_context", "status": "started"})
                context_text = await run_blocking(compose, memory, user_scope, text)
                run.emit("tool", {"name": "memory_context", "status": "completed"})
                run.span("context", estimated_memory_tokens=estimated_tokens(context_text))
                state = await run_workflow(req.session_id, text, want_report=action != "chat",
                                           memory_context=context_text,
                                           serial=os.getenv("AGENT_WORKFLOW_SERIAL") == "1")
                errors = state.get("errors", [])
                results = {name: state.get(name, {}) for name in
                           ("materials", "carbon_result", "market_result", "esg_result", "policy_result")}
                if errors and not any(results.values()):
                    raise HTTPException(502, "workflow_failed")
                evidence = citations(state)
                run.emit("tool", {"name": "assemble_result", "status": "completed"})
                result = {"session_id": req.session_id, "request_id": key, "trace_id": run.trace_id,
                          "status": "partial" if errors else "completed", "errors": errors,
                          "answer_status": "insufficient_evidence" if not evidence and not results["market_result"]
                          and results["carbon_result"].get("co2_reduction_tons") is None else "answered",
                          "citations": evidence, "replayed": False}
                if action == "chat":
                    reply = offline_digest(state)
                    if reply != INSUFFICIENT:
                        reply += "\n\n" + DEMO
                    result.update(reply=reply, task_plan=state.get("task_plan", {}), **results)
                    entries = [(f"用户: {text}", "chat"), (f"助手: {reply}", "chat")]
                else:
                    report = state.get("final_report") or ("# 部分结果摘要\n\n" + offline_digest(state) + "\n\n" + DEMO)
                    if errors:
                        report += "\n\n未完成环节：" + "、".join(
                            f'{item["node"]}（{item["category"]}）' for item in errors)
                    result["report_markdown"] = report
                    entries = [(f"报告请求: {text}\n\n{report}", action.replace("-", "_"))]
                if project is not None:
                    result["project"] = project
                await asyncio.sleep(0)
                publish = asyncio.create_task(run_blocking(memory.complete, user_scope, key, lease, result, entries))
                try:
                    await asyncio.shield(publish)
                except asyncio.CancelledError:
                    await publish
                    completed = True
                    raise
                completed = True
                return result
    except TimeoutError:
        raise HTTPException(504, "workflow_timeout") from None
    finally:
        try:
            if lease and not completed:
                await run_blocking(memory.abandon, user_scope, key, lease)
        finally:
            run.span("request", elapsed_ms=round((perf_counter()-run.started)*1000, 2),
                     completed=completed, model_attempts=run.calls)
            current_run.reset(context)


async def json_task(request, action, req):
    run = Run(uuid4().hex, _request_key(req, request), allow_remote=req.allow_remote and action != "project-analysis")
    job = asyncio.create_task(execute(request, action, req, run))
    try:
        while not job.done():
            await asyncio.wait({job}, timeout=.2)
            if not job.done() and await request.is_disconnected():
                raise HTTPException(499, "request_disconnected")
        return await job
    finally:
        if not job.done():
            job.cancel()
            with suppress(asyncio.CancelledError):
                await job


@app.post("/chat")
async def chat(req: ChatRequest, request: Request):
    return await json_task(request, "chat", req)


@app.post("/report")
async def report(req: ReportRequest, request: Request):
    return await json_task(request, "report", req)


@app.post("/project-analysis")
async def project_analysis(req: ProjectAnalysisRequest, request: Request):
    return await json_task(request, "project-analysis", req)


@app.post("/stream/{action}")
async def stream(action: str, request: Request):
    if action not in REQUESTS:
        raise HTTPException(404, "unknown_action")
    try:
        req = REQUESTS[action].model_validate(await request.json())
    except ValueError:
        raise HTTPException(422, "invalid_request") from None
    scope(request, req.session_id)
    key = _request_key(req, request)
    trace = uuid4().hex
    queue = asyncio.Queue()
    sequence = 0

    def frame(event, payload):
        nonlocal sequence
        sequence += 1
        body = json.dumps({"request_id": key, "trace_id": trace, "seq": sequence, **payload}, ensure_ascii=False)
        return f"id: {sequence}\nevent: {event}\ndata: {body}\n\n"

    async def run_and_send(run):
        try:
            result = await execute(request, action, req, run)
            text = result.get("reply") or result["report_markdown"]
            for i in range(0, len(text), 240):
                run.emit("text_delta", {"text": text[i:i+240]})
            run.emit("completed", {"result": result})
        except (HTTPException, StoreError) as exc:
            category = exc.detail if isinstance(exc, HTTPException) else exc.category
            run.emit("error", {"category": category})
        except asyncio.CancelledError:
            run.span("stream", status="cancelled")
            raise
        except Exception as exc:
            run.span("stream", status="failed", error_type=type(exc).__name__)
            run.emit("error", {"category": "internal_error"})

    async def generate():
        run = Run(trace, key, lambda event, data: queue.put_nowait((event, data)), allow_remote=req.allow_remote and action != "project-analysis")
        job = asyncio.create_task(run_and_send(run))
        try:
            yield frame("request", {"status": "accepted"})
            while True:
                try:
                    event, payload = await asyncio.wait_for(queue.get(), float(os.getenv("AGENT_HEARTBEAT", "2")))
                except TimeoutError:
                    yield frame("heartbeat", {})
                    continue
                yield frame(event, payload)
                if event in {"completed", "error"}:
                    break
        finally:
            job.cancel()
            with CancelScope(shield=True), suppress(asyncio.CancelledError):
                await job

    return StreamingResponse(generate(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no", "X-Trace-ID": trace,
    })


@app.get("/history")
async def history(session_id: SessionId, request: Request):
    items = await run_blocking(request.app.state.memory.history, scope(request, session_id))
    return {"session_id": session_id, "items": [{**row, "session_id": session_id} for row in items]}


@app.get("/facts")
async def facts(session_id: SessionId, request: Request):
    return {"items": await run_blocking(request.app.state.memory.facts, scope(request, session_id))}


@app.put("/facts")
async def set_fact(req: FactRequest, request: Request):
    if not req.confirmed:
        raise HTTPException(422, "explicit_confirmation_required")
    version = await run_blocking(request.app.state.memory.set_fact, scope(request, req.session_id),
                                 req.name, req.value, req.expected_version, req.ttl_days)
    return {"version": version}


@app.delete("/facts")
async def delete_fact(session_id: SessionId, name: str, request: Request):
    await run_blocking(request.app.state.memory.delete, scope(request, session_id), name)
    return {"deleted": True}


@app.delete("/history")
async def delete_session(session_id: SessionId, request: Request):
    await run_blocking(request.app.state.memory.delete, scope(request, session_id))
    return {"deleted": True}


@app.get("/health")
async def health(request: Request):
    kb = request.app.state.kb
    return {"status": "ok", "rag_mode": kb.mode, "chunks": len(kb.chunks),
            "embedding": kb.embedder.backend if kb.embedder else "disabled",
            "vector_index": ("numpy" if isinstance(kb.index, NumpyIndex) else "faiss") if kb.index else "disabled"}

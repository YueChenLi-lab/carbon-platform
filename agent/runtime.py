"""Request-scoped events and spans, with bounded local blocking work."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar, copy_context
from dataclasses import dataclass, field
import json
import logging
import os
from time import perf_counter
from typing import Callable

logger = logging.getLogger("uvicorn.error")
tool_workers = int(os.getenv("AGENT_TOOL_WORKERS", "4"))
workers = ThreadPoolExecutor(max_workers=tool_workers)
tool_slots = asyncio.Semaphore(tool_workers)


async def run_blocking(fn, *args, **kwargs):
    await tool_slots.acquire()
    loop = asyncio.get_running_loop()
    context = copy_context()
    try:
        future = loop.run_in_executor(workers, lambda: context.run(fn, *args, **kwargs))
    except BaseException:
        tool_slots.release()
        raise
    def release(done):
        tool_slots.release()
        if not done.cancelled():
            done.exception()
    future.add_done_callback(release)
    return await asyncio.shield(future)


@dataclass
class Run:
    trace_id: str
    request_id: str
    emit: Callable = lambda *_: None
    started: float = field(default_factory=perf_counter)
    allow_remote: bool = False
    calls: int = 0
    estimated_reserved_usd: float = 0
    spans: list[dict] = field(default_factory=list)

    def span(self, kind, **data):
        record = {"trace_id": self.trace_id, "request_id": self.request_id, "kind": kind, **data}
        self.spans.append(record)
        logger.info("agent_trace %s", json.dumps(record, ensure_ascii=False))


current_run: ContextVar[Run | None] = ContextVar("current_run", default=None)
current_node: ContextVar[str] = ContextVar("current_node", default="")

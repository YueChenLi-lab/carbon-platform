"""LangGraph async execution and explicitly comparable serial topology."""
import asyncio
from functools import lru_cache
import os
from time import perf_counter

from langgraph.graph import END, StateGraph
from langsmith import tracing_context

from agent.agents.carbon_agent import carbon_node
from agent.agents.esg_agent import esg_node
from agent.agents.market_agent import market_node
from agent.agents.material_agent import material_node
from agent.agents.planner_agent import planner_node
from agent.agents.policy_agent import policy_node
from agent.agents.report_agent import report_node
from agent.models.state import CarbonState, new_state
from agent.runtime import current_node, current_run

NODES = {"planner": planner_node, "material": material_node, "carbon": carbon_node,
         "market": market_node, "esg": esg_node, "policy": policy_node, "report": report_node}


def needs_node(name, state):
    plan = state.get("task_plan", {})
    if name == "planner":
        return True
    if name == "report":
        return state.get("want_report", True)
    if name == "material":
        return any(plan.get(f"needs_{node}") for node in ("material", "carbon", "market", "esg"))
    if name == "carbon":
        return plan.get("needs_carbon") or plan.get("needs_esg")
    return plan.get(f"needs_{name}")


def instrument(name, operation):
    async def execute(state):
        run = current_run.get()
        emit = run.emit if run else lambda *_: None
        if not needs_node(name, state):
            emit("node", {"node": name, "status": "skipped"})
            return {}
        started = perf_counter()
        status, category = "ok", None
        emit("node", {"node": name, "status": "started"})
        token = current_node.set(name)
        try:
            async with asyncio.timeout(float(os.getenv("AGENT_NODE_TIMEOUT", "8"))):
                delta = await operation(state)
                if errors := delta.get("errors"):
                    status, category = "degraded", errors[0]["category"]
                return delta
        except asyncio.CancelledError:
            status = "cancelled"
            raise
        except Exception as exc:
            status = "failed"
            category = ("timeout" if isinstance(exc, TimeoutError)
                        else getattr(exc, "category", "node_error"))
            return {"errors": [{"node": name, "category": category}]}
        finally:
            current_node.reset(token)
            elapsed = round((perf_counter() - started) * 1000, 3)
            emit("node", {"node": name, "status": status, "category": category, "elapsed_ms": elapsed})
            if run:
                run.span("node", node=name, status=status, category=category, elapsed_ms=elapsed)
    return execute


@lru_cache(maxsize=2)
def get_graph(serial=False):
    graph = StateGraph(CarbonState)
    for name, node in NODES.items():
        graph.add_node(name, instrument(name, node))
    graph.set_entry_point("planner")
    if serial:
        for source, target in zip(NODES, list(NODES)[1:]):
            graph.add_edge(source, target)
    else:
        for source, target in (
            ("planner", "material"), ("planner", "policy"),
            ("material", "carbon"), ("material", "market"), ("carbon", "esg"),
        ):
            graph.add_edge(source, target)
        graph.add_edge(["market", "esg", "policy"], "report")
    graph.add_edge("report", END)
    return graph.compile()


async def run_workflow(session_id, user_input, *, want_report=True, serial=False, memory_context=""):
    initial = new_state(session_id, user_input, want_report=want_report, memory_context=memory_context)
    with tracing_context(enabled=False):
        return await get_graph(serial).ainvoke(initial, config={"max_concurrency": 3})

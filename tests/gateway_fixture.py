"""Network fault injection for the test Gateway process only."""
import asyncio

from agent.api import main
from agent.api.main import app
from agent.graph.workflow import NODES

original = NODES["policy"]


async def policy(state):
    if "FIXTURE_TIMEOUT" in state["user_input"]:
        await asyncio.sleep(4)
    if "FIXTURE_EXCEPTION" in state["user_input"]:
        raise ValueError("fixture exception")
    return await original(state)


NODES["policy"] = policy


original_workflow = main.run_workflow


async def delayed_workflow(session, text, **kwargs):
    if "FIXTURE_WHOLE_TASK" in text:
        await asyncio.sleep(12)
    return await original_workflow(session, text, **kwargs)


main.run_workflow = delayed_workflow

"""Per-run working state. Parallel branches merge only evidence and errors."""
from operator import add
from typing import Annotated, TypedDict


class CarbonState(TypedDict, total=False):
    session_id: str
    user_input: str
    retrieval_query: str
    resolved_input: str
    abstain: bool
    want_report: bool
    task_plan: dict
    materials: dict
    carbon_result: dict
    market_result: dict
    esg_result: dict
    policy_result: dict
    final_report: str
    memory_context: str
    evidence: Annotated[list[dict], add]
    errors: Annotated[list[dict], add]


def new_state(session_id, user_input, *, want_report=True, memory_context=""):
    return CarbonState(session_id=session_id, user_input=user_input, retrieval_query=user_input,
                       want_report=want_report, memory_context=memory_context)

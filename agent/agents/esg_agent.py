"""ESG references and read-only platform statistics."""
from agent.agents.evidence import evidence_text, retrieve
from agent.runtime import run_blocking
from agent.tools import db_tools


async def esg_node(state):
    chunks = await retrieve(state, "esg")
    stats = await run_blocking(db_tools.esg_summary)
    return {"esg_result": {"esg_score": None, "sdg_mapping": [],
                           "esg_summary": evidence_text(chunks),
                           "platform_demo_stats": stats,
                           "project_demo_estimate": state.get("carbon_result", {}).get("co2_reduction_tons")},
            "evidence": chunks[:2]}

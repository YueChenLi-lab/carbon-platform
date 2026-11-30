"""Extract policy excerpts without inferring eligibility or deadlines."""
from agent.agents.evidence import evidence_text, retrieve


async def policy_node(state):
    chunks = await retrieve(state, "policy")
    return {"policy_result": {
        "matched_policies": [item["section"] for item in chunks[:2]],
        "possible_subsidies": evidence_text(chunks),
        "compliance_note": "现存资料为待核实的政策摘要，无法确认当前补贴金额、期限或资格。",
    }, "evidence": chunks[:2]}

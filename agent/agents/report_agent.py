"""Local evidence digest and optional synthesis over public excerpts."""
from pydantic import BaseModel, Field

from agent.agents.evidence import DEMO, INSUFFICIENT, citations
from agent.llm.service import LLMServiceError, llm_service

SECTIONS = {
    "materials": ("建筑固废资源化", "resourcing_plan"),
    "carbon_result": ("碳核算参考", "explanation"),
    "market_result": ("供需数据", "match_reasoning"),
    "esg_result": ("ESG 参考", "esg_summary"),
    "policy_result": ("政策参考", "possible_subsidies"),
}


class Synthesis(BaseModel):
    summary: str = Field(min_length=1, max_length=1100)
    source_ids: list[str] = Field(min_length=1, max_length=5)


def offline_digest(state):
    lines = []
    for key, (title, field) in SECTIONS.items():
        result = state.get(key)
        if not result:
            continue
        text = result[field]
        if key == "carbon_result" and result["co2_reduction_tons"] is not None:
            text = f"演示估算 {result['co2_reduction_tons']} tCO2e，{result['green_points']} 绿色积分。\n\n{text}"
        if key == "market_result":
            text += "\n\n平台项目：" + ("、".join(result["recommended_projects"]) or "无记录")
        if key == "esg_result":
            stats = result["platform_demo_stats"]
            text += f"\n\n平台演示记录：{stats['n']} 个项目，累计处理固废 {stats['w']} 吨。"
        lines.extend((f"## {title}", text))
    return "\n\n".join(lines) or INSUFFICIENT


async def report_node(state):
    digest = offline_digest(state)
    local = f"# 离线工具与证据摘要\n\n{digest}\n\n{DEMO}"
    public = [{"id": entry["chunk_id"], "excerpt": entry["text"][:260]}
              for entry in citations(state) if entry["visibility"] == "public"][:4]
    if not llm_service.enabled() or not public:
        return {"final_report": local}
    try:
        summary = await llm_service.structured("report",
            "综合公开知识库片段。仅在片段支持时陈述，标记政策摘要和演示系数。"
            "JSON 包含 summary 字符串与 source_ids 字符串数组。仅引用给定 id。禁止给出实际合规结论。",
            {"question": state["user_input"], "excerpts": public}, Synthesis,
            lambda: {"summary": "离线模型桩仅验证调用链，详细证据见下方。",
                     "source_ids": [public[0]["id"]]}, max_tokens=650)
        ids = set(summary.source_ids)
        if not ids <= {entry["id"] for entry in public}:
            raise LLMServiceError("invalid_model_citation")
        refs = " ".join(f"[{source}]" for source in sorted(ids))
        return {"final_report": f"# 报告\n\n{summary.summary}\n\n资料 {refs}\n\n{digest}\n\n{DEMO}"}
    except LLMServiceError as exc:
        return {"final_report": local, "errors": [{"node": "report", "category": exc.category}]}

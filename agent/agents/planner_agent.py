"""Rule-based intent with optional schema-checked language calls."""
import os
import re

from pydantic import BaseModel, Field

from agent.llm.service import LLMServiceError, llm_service
from agent.models.state import CarbonState
from agent.runtime import current_run

INTENTS = {
    "material": ("吨", "混凝土", "砖", "废料", "资源化", "回收", "建渣", "砂浆", "骨料", "筛分", "25177", "25176"),
    "carbon": ("碳", "co2", "减排", "积分", "ipcc", "排放"),
    "market": ("卖", "采购", "供需", "匹配", "收益", "买家"),
    "esg": ("esg", "sdg", "披露", "gri", "ifrs", "供应链透明", "健康安全"),
    "policy": ("政策", "补贴", "合规", "双碳", "规划", "政府投资"),
}
CURRENT_ONLY = re.compile(r"官方核证.{0,10}(证书|编号)|(?:最新|本月|今年).{0,25}(?:截止|限值|电网排放因子|补贴|原文)")


class Plan(BaseModel):
    needs_material: bool
    needs_carbon: bool
    needs_market: bool
    needs_esg: bool
    needs_policy: bool


class Rewrite(BaseModel):
    query: str = Field(min_length=1, max_length=200)


def plan_intent(text, want_report=False):
    text = text.casefold()
    comprehensive = any(word in text for word in ("综合分析", "完整方案", "综合报告", "完整报告"))
    return {f"needs_{name}": (want_report and comprehensive) or any(word in text for word in words)
            for name, words in INTENTS.items()}


def resolve_followup(question, memory):
    if not re.search(r"这个|上次|刚才|继续|该项目|再算", question):
        return question
    concrete = next((line.split("用户:", 1)[-1].strip() for line in memory.splitlines()
                     if line.startswith("近期对话") and "用户:" in line), "")
    if not concrete and "上次" in question:
        concrete = next((line.split("用户:", 1)[-1].strip() for line in memory.splitlines()
                         if line.startswith("历史用户陈述") and "用户:" in line), "")
    confirmed_qty = re.search(r"用户确认事实 v\d+：混凝土吨数 = (\d{1,10}(?:\.\d{1,4})?)(?:\s*吨)?$", memory, re.M)
    if confirmed_qty and "吨" not in question:
        return question + f"\n用户确认工作数据：混凝土 {confirmed_qty[1]} 吨"
    return f"{question}\n近期用户输入：{concrete}" if concrete else question


async def planner_node(state: CarbonState):
    query = state["user_input"]
    effective = resolve_followup(query, state.get("memory_context", ""))
    rules = plan_intent(effective, state.get("want_report", False))
    plan = rules
    errors = []
    unsupported = bool(CURRENT_ONLY.search(query))
    reason = "规则识别"
    if unsupported:
        return {"task_plan": {**{key: False for key in rules}, "reasoning": "现有资料无法核实请求"},
                "retrieval_query": "", "abstain": True}
    if llm_service.enabled() and (not any(rules.values()) or os.getenv("AGENT_MODEL_POLICY") == "all_high"):
        try:
            result = await llm_service.structured("intent",
                "为建筑固废助手标注意图。只输出 JSON 布尔字段 needs_material、needs_carbon、needs_market、needs_esg、needs_policy。",
                {"question": query}, Plan, lambda: rules)
            plan = {key: rules[key] or enabled for key, enabled in result.model_dump().items()}
            reason = "模型分类与规则约束"
        except LLMServiceError as exc:
            errors.append({"node": "planner", "category": exc.category})
    rewritten = effective
    if llm_service.enabled() and os.getenv("AGENT_QUERY_REWRITE") == "1" and any(plan.values()):
        try:
            result = await llm_service.structured("rewrite",
                "提取建筑固废检索关键词。保留原数字和标准号。JSON 仅含字符串 query。",
                {"question": query}, Rewrite, lambda: {"query": query[:200]}, max_tokens=150)
            rewritten = effective + "\n" + result.query
        except LLMServiceError as exc:
            errors.append({"node": "planner", "category": exc.category})
    run = current_run.get()
    if run:
        run.span("route", node="planner", routing_reason=reason, routing_method="model+rule" if plan is not rules else "rule")
    return {"task_plan": {**plan, "reasoning": reason}, "retrieval_query": rewritten,
            "resolved_input": effective, "errors": errors}

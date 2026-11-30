"""Extract an explicit and unambiguous quantity and retrieve local guidance."""
import re

from agent.agents.evidence import evidence_text, retrieve

TONS = r"(?<![\d.,-])(\d{1,10}(?:\.\d{1,4})?)\s*(?:公吨|吨)"
CONCRETE_TONS = re.compile(rf"(?:混凝土(?:块|废料)?\s*[:：]?\s*{TONS}|{TONS}\s*(?:的)?(?:废旧)?混凝土)")
MATERIALS = ("混凝土", "砖瓦", "青砖", "砂浆", "钢筋")


def material_facts(text):
    types = [word for word in MATERIALS if word in text]
    quantities = re.findall(TONS, text)
    matched = CONCRETE_TONS.search(text)
    if len(quantities) == 1 and len(types) == 1 and matched:
        return "混凝土", float(matched[1] or matched[2]), True
    quantity = float(quantities[0]) if len(quantities) == 1 else None
    return "、".join(types) or "待确认", quantity, False


async def material_node(state):
    chunks = await retrieve(state, "waste")
    work = state.get("resolved_input", state["user_input"])
    known_type, quantity, concrete_amount = material_facts(work)
    return {"materials": {"waste_type": known_type, "estimated_quantity_tons": quantity,
                          "confirmed_concrete_quantity": concrete_amount,
                          "recoverable_rate": "见适用材料的知识库演示区间",
                          "conversion_ratio": "见引用片段",
                          "recommended_products": [],
                          "resourcing_plan": evidence_text(chunks)},
            "evidence": chunks[:2]}

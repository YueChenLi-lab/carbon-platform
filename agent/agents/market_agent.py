"""Read existing product and project data using deterministic tools."""
from agent.rag.knowledge_base import tokens
from agent.runtime import run_blocking
from agent.tools import db_tools


def _lookup(query, materials):
    terms = set(tokens(query + materials.get("waste_type", "")))
    products = db_tools.list_products()
    def score(row):
        return len(terms.intersection(tokens(f"{row['name']} {row['subtitle']}")))
    ranked = sorted(products, key=lambda row: (-score(row), row["id"]))
    projects = db_tools.top_projects_by_recycled_material(limit=3)
    return {"recommended_products": [row["name"] for row in ranked[:3] if score(row)],
            "recommended_projects": [row["name"] for row in projects],
            "match_reasoning": "产品按名称及副标题词项匹配；项目按平台再生材料量列出。",
            "estimated_revenue_note": "平台数据仅供演示，尚未进行报价或收益估算。"}


async def market_node(state):
    return {"market_result": await run_blocking(_lookup, state["user_input"], state.get("materials", {}))}

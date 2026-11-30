"""Deterministic demonstration accounting with explicit data requirements."""
from agent.agents.evidence import evidence_text, retrieve

NATURAL_AGGREGATE_FACTOR = 0.005
CEMENT_CLINKER_FACTOR = 0.75
RECYCLED_PRODUCTION_FACTOR = 0.0015
POINTS_PER_TON_CO2 = 100


def estimate_co2_reduction(estimated_quantity_tons, recoverable_rate_mid=0.65):
    if not estimated_quantity_tons or estimated_quantity_tons <= 0:
        return 0.0
    recovered = estimated_quantity_tons * recoverable_rate_mid
    return round(recovered * (NATURAL_AGGREGATE_FACTOR - RECYCLED_PRODUCTION_FACTOR), 3)


def to_green_points(co2_tons):
    return int(round(co2_tons * POINTS_PER_TON_CO2))


async def carbon_node(state):
    chunks = await retrieve(state, "carbon")
    materials = state.get("materials", {})
    qty = materials.get("estimated_quantity_tons")
    applicable = qty is not None and materials.get("confirmed_concrete_quantity", False)
    co2 = estimate_co2_reduction(qty) if applicable else None
    return {"carbon_result": {
        "co2_reduction_tons": co2, "green_points": to_green_points(co2) if co2 is not None else None,
        "factors_used": {"natural_aggregate_factor": NATURAL_AGGREGATE_FACTOR,
                         "recycled_production_factor": RECYCLED_PRODUCTION_FACTOR,
                         "demo_recoverable_rate": .65} if applicable else {},
        "explanation": evidence_text(chunks),
        "caveats": "仅估算骨料替代。需明确混凝土吨数，示例结果未经核证。",
    }, "evidence": chunks[:2]}

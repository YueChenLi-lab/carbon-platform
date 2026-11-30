"""Bounded prompt context with separate, explicitly labeled memory provenance."""
import os


def estimated_tokens(text):
    # Conservative UTF-8 byte estimate, with provider framing counted at the call site.
    return len(text.encode("utf-8"))


def compose(store, scope, query):
    budget = int(os.getenv("AGENT_MEMORY_TOKEN_BUDGET", "1200"))
    lines = []

    def add(text, cap):
        nonlocal budget
        if budget < 1:
            return
        flat = " ".join(text.splitlines())
        snippet = flat.encode("utf-8")[:min(cap, budget - bool(lines))].decode("utf-8", errors="ignore")
        if snippet:
            lines.append(snippet)
            budget -= estimated_tokens(snippet) + int(len(lines) > 1)

    for fact in store.facts(scope)[:4]:
        add(f'用户确认事实 v{fact["version"]}：{fact["name"]} = {fact["value"]}', 220)
    records = store.history(scope, 80)
    recent = records[-4:]
    for row in reversed(recent):
        if row["kind"] == "chat":
            add(f'近期对话（{row["created_at"]}）：{row["content"]}', 120)
    if budget > 120:
        for row in store.recall(scope, query, exclude_recent=4):
            add(f'历史用户陈述（{row["created_at"]}）：{row["content"]}', 180)
    return "\n".join(lines)

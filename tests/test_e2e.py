import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from time import monotonic, sleep

import requests

from tests.conftest import AUTH, SECOND_AUTH, stop

QUESTION = "请综合分析100吨混凝土资源化、碳减排、市场、政策及 ESG。"


def http(method, base, route, status=200, headers=AUTH, **kwargs):
    result = requests.request(method, base + route, headers=headers, timeout=10, **kwargs)
    assert result.status_code == status, (route, result.status_code, result.text[:400])
    return result


def events(response):
    name = None
    for line in response.iter_lines(decode_unicode=True):
        if line.startswith("event: "):
            name = line[7:]
        if line.startswith("data: "):
            yield name, json.loads(line[6:])


def test_existing_http_paths(running):
    web, gateway, _, database = running
    assert "碳循景" in http("GET", web, "/").content.decode("utf-8")
    assert "agentStream" in http("GET", web, "/app.js").content.decode("utf-8")
    assert http("GET", gateway, "/health").json()["embedding"] == "hash-ngram-v2"
    assert http("GET", web, "/api/agent/health").json()["status"] == "ok"
    products = http("GET", web, "/api/products").json()
    assert products
    item = http("POST", web, "/api/products", 201, json={"name": "network fixture", "price": 12}).json()
    path = f"/api/products/{item['id']}"
    http("PUT", web, path, json={"name": "updated fixture", "price": 13})
    assert http("GET", web, path).json()["name"] == "updated fixture"
    project = http("POST", web, "/api/map/projects", 201, json={"name": "project fixture", "district": "杨浦"}).json()
    assert http("GET", web, f"/api/map/projects/{project['id']}").json()["id"] == project["id"]
    assert http("GET", web, "/api/map/projects").json()
    for route in ("/api/esg", "/api/stats", "/api/account"):
        assert http("GET", web, route).json()
    for route, fields, output in (
        ("chat", {"message": QUESTION}, "reply"), ("report", {"message": QUESTION}, "report_markdown"),
        ("project-analysis", {"project_id": project["id"]}, "report_markdown"),
    ):
        item = http("POST", web, "/api/agent/" + route, json={"session_id": "sync", **fields}).json()
        assert item[output]
    assert len(http("GET", web, "/api/agent/history?session_id=sync").json()["items"]) == 4
    http("GET", web, "/api/agent/history?session_id=sync", 401, headers={})
    assert not http("GET", web, "/api/agent/history?session_id=sync", headers=SECOND_AUTH).json()["items"]
    with sqlite3.connect(database) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"products", "map_projects", "carbon_ledger", "memory_store", "agent_facts", "agent_runs"} <= tables


def test_proxy_is_real_time_and_idempotent(running):
    web = running[0]
    body = {"session_id": "ordered", "request_id": "same-run", "message": QUESTION}
    start = monotonic()
    with http("POST", web, "/api/agent/stream/report", json=body, stream=True) as response:
        iterator = events(response)
        assert response.encoding.lower() == "utf-8"
        first = next(iterator)
        first_time = monotonic()
        assert first[0] == "request"
        all_events = [first, *iterator]
    assert monotonic() - first_time > .35
    assert first_time - start < 2
    assert {name for name, _ in all_events} >= {"request", "heartbeat", "node", "evidence", "tool", "text_delta", "completed"}
    assert [data["seq"] for _, data in all_events] == list(range(1, len(all_events) + 1))
    assert {data["trace_id"] for _, data in all_events} == {response.headers["X-Trace-ID"]}
    replay = http("POST", web, "/api/agent/report", json=body).json()
    assert replay["replayed"] and replay["report_markdown"] == all_events[-1][1]["result"]["report_markdown"]
    http("POST", web, "/api/agent/report", 409, json={**body, "message": "changed"})
    assert len(http("GET", web, "/api/agent/history?session_id=ordered").json()["items"]) == 1


def test_parallel_timeout_exception_and_duplicate(running):
    web = running[0]
    body = {"session_id": "concurrent", "request_id": "shared", "message": QUESTION}
    def report(payload):
        return requests.post(web + "/api/agent/report", headers=AUTH, json=payload, timeout=10)
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [pool.submit(report, item) for item in
                (body, body, {**body, "request_id": "t", "message": QUESTION + " FIXTURE_TIMEOUT"},
                 {**body, "request_id": "e", "message": QUESTION + " FIXTURE_EXCEPTION"})]
        results = [job.result() for job in jobs]
    assert sorted(res.status_code for res in results[:2]) == [200, 409]
    for response, category in zip(results[2:], ("timeout", "node_error")):
        assert response.status_code == 200, response.text
        parsed = response.json()
        assert parsed["status"] == "partial" and "未完成环节" in parsed["report_markdown"]
        assert {"node": "policy", "category": category} in parsed["errors"]


def test_cancel_over_flask_during_work(running):
    web = running[0]
    body = {"session_id": "cancelled", "request_id": "retry", "message": QUESTION + " FIXTURE_TIMEOUT"}
    with http("POST", web, "/api/agent/stream/report", json=body, stream=True) as response:
        for kind, data in events(response):
            if kind == "node" and data["node"] == "policy" and data["status"] == "started":
                break
        else:
            raise AssertionError("No active policy node")
    sleep(.7)
    assert not http("GET", web, "/api/agent/history?session_id=cancelled").json()["items"]
    res = http("POST", web, "/api/agent/report", json=body).json()
    assert res["status"] == "partial" and not res["replayed"]


def test_facts_multiturn_abstention_and_deletion(running):
    web = running[0]
    session = "memory"
    fact = {"session_id": session, "name": "混凝土吨数", "value": "42", "confirmed": True, "expected_version": 0}
    http("PUT", web, "/api/agent/facts", 422, json={**fact, "confirmed": False})
    assert http("PUT", web, "/api/agent/facts", json=fact).json()["version"] == 1
    assert http("PUT", web, "/api/agent/facts", json={**fact, "expected_version": 1, "value": "50"}).json()["version"] == 2
    http("PUT", web, "/api/agent/facts", 409, json=fact)
    assert not http("GET", web, f"/api/agent/facts?session_id={session}", headers=SECOND_AUTH).json()["items"]
    reply = http("POST", web, "/api/agent/chat", json={"session_id": session, "message": "这个项目再算一次碳减排"}).json()
    assert reply["materials"]["estimated_quantity_tons"] == 50
    for question in ("月球背面的地表温度是多少？", "上海各区本月补贴申请截止日是哪天？",
                     "GB/T 25177 最新版每项检测的精确限值是多少？"):
        result = http("POST", web, "/api/agent/chat", json={"session_id": session, "message": question}).json()
        assert result["answer_status"] == "insufficient_evidence" and not result["citations"]
    http("DELETE", web, f"/api/agent/history?session_id={session}")
    assert not http("GET", web, f"/api/agent/facts?session_id={session}").json()["items"]
    assert not http("GET", web, f"/api/agent/history?session_id={session}").json()["items"]


def test_stream_terminal_error(running):
    web = running[0]
    with http("POST", web, "/api/agent/stream/project-analysis",
              json={"session_id": "missing", "project_id": 999999}, stream=True) as response:
        decoded = list(events(response))
    assert decoded[0][0] == "request"
    assert decoded[-1][0] == "error"
    assert decoded[-1][1]["category"] == "project_not_found"



def test_whole_task_timeout_is_retryable(running):
    web = running[0]
    body = {"session_id": "task-timeout", "request_id": "task-1",
            "message": QUESTION + " FIXTURE_WHOLE_TASK"}
    result = http("POST", web, "/api/agent/report", 504, json=body)
    assert result.json()["detail"] == "workflow_timeout"
    assert not http("GET", web, "/api/agent/history?session_id=task-timeout").json()["items"]


def test_gateway_unavailable_isolated_from_crud(running):
    web, _, proc, _ = running
    stop(proc)
    http("POST", web, "/api/agent/chat", 503, json={"session_id": "outage", "message": QUESTION})
    http("POST", web, "/api/agent/stream/chat", 503, json={"session_id": "outage", "message": QUESTION})
    assert http("GET", web, "/api/products").json()

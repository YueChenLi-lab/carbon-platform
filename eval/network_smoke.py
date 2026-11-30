"""Network smoke test against a baseline checkout or the current code."""
import argparse
import math
import psutil
import json
import os
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import requests

def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]

def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path)
    parser.add_argument("--samples", type=int, default=10)
    parser.add_argument("--browser-only", action="store_true",
                        help="Render the served baseline frontend, then exit before Agent requests")
    args = parser.parse_args()
    if args.samples < 1:
        parser.error("--samples must be positive")
    root = args.checkout.resolve()
    for key in list(os.environ):
        if key.startswith(("AGENT_", "RAG_", "DEEPSEEK_", "LANGSMITH_", "LANGCHAIN_")):
            del os.environ[key]
    os.environ.update(AGENT_LLM_MODE="offline", OMP_NUM_THREADS="1", NO_PROXY="127.0.0.1,localhost")
    def stop(proc):
        try:
            children = psutil.Process(proc.pid).children(recursive=True)
        except psutil.NoSuchProcess:
            children = []
        for child in reversed(children):
            try:
                child.terminate()
            except psutil.NoSuchProcess:
                pass
        psutil.wait_procs(children, timeout=3)
        if proc.poll() is None:
            proc.terminate()
        proc.wait(timeout=8)
    sys.path.insert(0, str(root))
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        os.environ.update(CARBON_DB_PATH=str(tmp / "demo.db"), DEEPSEEK_API_KEY="")
        gateway_port, flask_port = port(), port()
        os.environ["AGENT_SERVICE_URL"] = f"http://127.0.0.1:{gateway_port}"
        os.environ["FLASK_FIXTURE_PORT"] = str(flask_port)
        flask_code = """
import os, sys
from backend import app as backend
backend.DB_PATH = os.environ['CARBON_DB_PATH']
sys.path.insert(0, os.path.abspath('backend'))
sys.modules['app'] = backend
import seed
seed.DB_PATH = backend.DB_PATH
seed.seed()
backend.app.run(port=int(os.environ['FLASK_FIXTURE_PORT']), threaded=True)
"""
        procs = []
        try:
            for name, command in (
                ("flask", ["-c", flask_code]),
                ("gateway", ["-m", "uvicorn", "agent.api.main:app", "--port", str(gateway_port)]),
            ):
                with open(tmp / (name+".log"), "w") as log:
                    procs.append(subprocess.Popen([sys.executable, *command], cwd=root, stdout=log, stderr=log))
            proxy, gateway = f"http://127.0.0.1:{flask_port}", os.environ["AGENT_SERVICE_URL"]
            for url in (proxy, gateway+"/health"):
                for _ in range(100):
                    try:
                        if requests.get(url, timeout=1).ok:
                            break
                    except requests.RequestException:
                        pass
                    time.sleep(.1)
                else:
                    for log in tmp.glob("*.log"):
                        print(log.read_text(errors="replace"))
                    raise RuntimeError("startup failed")
            if args.browser_only:
                from playwright.sync_api import expect, sync_playwright
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(channel=os.getenv("BROWSER_CHANNEL", "msedge") or None)
                    page = browser.new_page(
                        ignore_https_errors=os.getenv("BROWSER_ALLOW_LOCAL_TLS_INTERCEPT") == "1")
                    page.goto(proxy + "/#/agent", wait_until="domcontentloaded", timeout=60000)
                    expect(page.get_by_role("heading", name="Agent 助手")).to_be_visible(timeout=40000)
                    expect(page.get_by_placeholder("例如：1200吨混凝土如何资源化利用？")).to_be_visible()
                    browser.close()
                print("Agent page and chat form rendered")
                return
            data = {}
            def sample(label, method, url, expected=200, **kw):
                start = time.perf_counter()
                res = requests.request(method, url, timeout=45, **kw)
                data.setdefault(label, []).append(round((time.perf_counter()-start)*1000, 2))
                assert res.status_code == expected, (label, res.status_code, res.text[:300])
                return res
            sample("html", "GET", proxy+"/")
            assert b"AgentPage" in sample("frontend_js", "GET", proxy+"/app.js").content
            products = sample("products", "GET", proxy+"/api/products").json()
            projects = sample("projects", "GET", proxy+"/api/map/projects").json()
            product_id = products[0]["id"]
            sample("product_detail", "GET", proxy+f"/api/products/{product_id}")
            payload = {"name":"Fixture", "price":22}
            sample("product_create", "POST", proxy+"/api/products", expected=201, json=payload)
            sample("product_update", "PUT", proxy+f"/api/products/{product_id}", json=payload)
            sample("project_create", "POST", proxy+"/api/map/projects", expected=201, json={"name":"Fixture","district":"杨浦"})
            sample("health", "GET", gateway+"/health")
            for n in range(args.samples):
                body = {"session_id": f"baseline-{n}", "message":"100 吨混凝土如何资源化和碳减排？"}
                sample("chat", "POST", proxy+"/api/agent/chat", json=body)
                sample("report", "POST", proxy+"/api/agent/report", json=body)
                sample("project_analysis", "POST", proxy+"/api/agent/project-analysis", json={"session_id": body["session_id"], "project_id":projects[0]["id"]})
                sample("history", "GET", proxy+"/api/agent/history", params={"session_id":body["session_id"]})
            stop(procs[-1])
            sample("gateway_down", "POST", proxy+"/api/agent/chat", expected=503, json=body)
            sample("products_while_down", "GET", proxy+"/api/products")
            print(json.dumps({k: {"n":len(v), "p50_ms":statistics.median(v), "p95_ms":sorted(v)[math.ceil(.95*len(v))-1]} for k,v in data.items()}, indent=2))
        finally:
            for proc in procs:
                if proc.poll() is None:
                    stop(proc)

if __name__ == "__main__":
    run()

import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

import psutil
import pytest
import requests

ROOT = Path(__file__).resolve().parents[1]
AUTH = {"Authorization": "Bearer ci-user-a"}
SECOND_AUTH = {"Authorization": "Bearer ci-user-b"}


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def ready(url, proc, log):
    deadline = time.monotonic() + 16
    while proc.poll() is None and time.monotonic() < deadline:
        try:
            if requests.get(url, timeout=.4).ok:
                return
        except requests.RequestException:
            pass
        time.sleep(.12)
    raise AssertionError(log.read_text("utf-8", errors="replace")[-4000:])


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


@pytest.fixture(scope="module")
def running(tmp_path_factory):
    directory = tmp_path_factory.mktemp("network")
    agent_port, web_port = free_port(), free_port()
    gateway = f"http://127.0.0.1:{agent_port}"
    web = f"http://127.0.0.1:{web_port}"
    path = directory / "fixture.db"
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("AGENT_", "RAG_", "DEEPSEEK_", "LANGSMITH_", "LANGCHAIN_"))}
    if os.getenv("RAG_VECTOR_INDEX") == "numpy":
        env["RAG_VECTOR_INDEX"] = "numpy"
    env.update(CARBON_DB_PATH=str(path), FLASK_FIXTURE_PORT=str(web_port), AGENT_SERVICE_URL=gateway,
               PYTHONUTF8="1", NO_PROXY="127.0.0.1,localhost", OMP_NUM_THREADS="1",
               AGENT_LLM_MODE="stub", AGENT_STUB_DELAY=".8", AGENT_NODE_TIMEOUT="1.5",
               AGENT_TASK_TIMEOUT="5", AGENT_HEARTBEAT=".15", AGENT_USERS_JSON=json.dumps({"a": "ci-user-a", "b": "ci-user-b"}))
    subprocess.run([sys.executable, "backend/seed.py"], cwd=ROOT, env=env, check=True,
                   capture_output=True, timeout=12)
    flask_code = ("from backend.app import app; import os; "
                  "app.run(port=int(os.environ['FLASK_FIXTURE_PORT']), threaded=True)")
    processes = []
    try:
        for name, args, url in (("flask", ["-c", flask_code], web),
                                ("gateway", ["-m", "uvicorn", "tests.gateway_fixture:app", "--port",
                                             str(agent_port), "--no-access-log"], gateway+"/health")):
            logfile = directory / f"{name}.log"
            with logfile.open("wb") as log:
                proc = subprocess.Popen([sys.executable, *args], cwd=ROOT, env=env,
                                        stdout=log, stderr=log)
            processes.append(proc)
            ready(url, proc, logfile)
        yield web, gateway, processes[-1], path
    finally:
        for proc in reversed(processes):
            if proc.poll() is None:
                stop(proc)

# 碳循景 · 建筑固废循环利用平台

Flask + SQLite 提供产品、循环地图、碳账户和 ESG 页面。独立 FastAPI Gateway 提供 Agent 工作流，通过 Flask 同源代理接入 `#/agent`。默认模式使用本地工具和知识库摘要。平台碳估算采用演示系数，政策资料为待核验摘要。

## 本地运行

实测环境使用 CPython 3.12.11 x64。先在仓库根目录安装固定依赖。下列命令在激活虚拟环境后执行。

```bash
python -m pip install -r requirements-offline.lock
python -m pip check
```

先将两个终端的 `CARBON_DB_PATH` 都设为同一**新建演示文件**的绝对路径。PowerShell 示例为 `$env:CARBON_DB_PATH = "$PWD/carbon-demo.db"`。种子脚本会重建目标演示表，请只对演示文件运行。

```bash
python backend/seed.py
python backend/app.py
```

另一个终端从仓库根目录启动 Gateway。

```bash
python -m agent.run
```

打开 [平台](http://127.0.0.1:8000/) 或 [Agent 助手](http://127.0.0.1:8000/#/agent)。Gateway 默认监听回环地址 8100。Flask 通过 `AGENT_SERVICE_URL` 覆盖代理地址。服务不可用时 Agent 路由返回 503，业务路由继续工作。网页沿用原有静态 CDN 依赖。FAISS 原生库无法加载时，可用 `RAG_VECTOR_INDEX=numpy` 运行兼容的精确向量搜索。

## API 和复现

| 路径（经 Flask） | 用法 |
| --- | --- |
| POST `/api/agent/chat`、`/report`、`/project-analysis` | 原 JSON 请求及主要响应字段继续可用。新增状态、错误、引用和 trace ID |
| POST `/api/agent/stream/{chat,report,project-analysis}` | 复用同一请求体，以 SSE 返回进度和结果 |
| GET/DELETE `/api/agent/history?session_id=…` | 读取历史或删除该会话的历史、事实与回放记录 |
| GET/PUT/DELETE `/api/agent/facts` | 读取、确认/更新或删除带版本和有效期的事实 |
| GET `/api/agent/health` | Gateway 健康、检索模式和向量类型 |

```bash
python -m pytest -q
python -m eval.rag --output eval-results/rag
python -m eval.workflow --output eval-results/workflow.json
python -m eval.network_smoke . --samples 10
```

用户/会话隔离、幂等键、SSE 事件与故障恢复见 [架构和运行配置](docs/architecture.md)。串并行、索引与模型路由的逐条数据及限制见 [验收报告](docs/verification.md)。领域节点的架构决策见 [ADR](docs/adr/001-single-agent-domain-graph.md)。原基线说明保留于 [README2](README2.md)。

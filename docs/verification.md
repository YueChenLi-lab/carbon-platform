# 验收报告

## 环境和范围

2026-11-30 在 Windows x64、CPython 3.12.11 下验证，基线为 `4337fb377f0f57634d4408f0f7e7054e2316ad13`。基线工作树无未提交改动，仓库内无 AGENTS.md 或测试目录。离线环境固定 Flask 3.1.2、FastAPI 0.116.1、LangGraph 0.6.6、LangChain Core 0.3.75、FAISS 1.12.0、NumPy 2.2.6，见 [完整锁文件](../requirements-offline.lock)。可选环境验证了 sentence-transformers 5.1.0、torch 2.8.0+cpu、FAISS 1.12.0 可一起导入。Windows 受限沙箱曾出现 FAISS DLL 初始化失败，使用同一隔离环境在允许原生 DLL 加载的执行环境完成回归。

两版真实启动 Flask 和 Uvicorn，通过回环地址发出 HTTP 请求，使用独立 SQLite 演示库。基线验证产品列表、详情、创建和更新，项目列表与创建，HTML/JS、Gateway health、经 Flask 的 chat/report/project-analysis/history，以及 Gateway 停机后 Agent 503 和产品接口仍可用。原工作流串行执行七节点，按类别从 FAISS 取哈希向量候选，并在 chat 执行 Report 后丢弃文本。缺少密钥时 Planner、领域节点及 Report 中的原 LLM 入口会重试。原版 history 读取会话，长期向量召回未实际接入提示。

最后一轮 FAISS 路径离线回归为 **12 通过，1 个可选浏览器用例默认跳过**。保留 NumPy 兼容路径后，使用该路径的最终离线回归同样为 **12 通过、1 跳过**。原版 Edge 渲染验证通过，确认 Agent 页面及聊天表单可见。新版另外运行了可选 Edge 浏览器测试，报告取消与重新生成、引用展开入口、聊天和历史记录通过。网络用例还验证了 SSE 首帧与心跳、序号、UTF-8、并发和重复提交、节点超时/异常、整任务超时、终止错误帧、Flask 代理断连、部分降级、事实确认和版本冲突、会话隔离和删除。最终把 Edge 与完整套件合并重跑的请求因自动审批额度耗尽未能执行。没有推送分支，GitHub Actions 工作流已配置，结果来自本机执行。

## 原版与新版 HTTP 延迟

每项 Agent 接口 10 次。P95 采用最近秩（样本量 10 时为最大值）。含本地代理和 SQLite，单位毫秒。

| 旧路径 | 基线 P50 / P95 | 新版 P50 / P95 |
| --- | ---: | ---: |
| chat | 18,099.2 / 18,323.7 | 79.2 / 158.4 |
| report | 18,080.6 / 18,280.0 | 67.7 / 79.4 |
| project-analysis | 18,102.5 / 18,327.4 | 85.1 / 135.6 |
| history | 43.9 / 71.9 | 35.4 / 45.3 |

前后均无模型密钥。主要差异来自新版默认完成本地处理，基线等待失败重试。运行样本包括冷启动后的首次调用。停机 503 两版均通过，单次停机探测延迟受系统连接处理影响。详细结果见 [基线](evidence/network-baseline.json) 和 [新版](evidence/network-upgrade.json)。从基线 checkout 复现时运行 `python -m eval.network_smoke <baseline-checkout> --samples 10`。

## 检索

使用 [carbon-golden-v1](../eval/golden.v1.json) 的 48 条逐题标注查询（含 5 条跨文档、6 条无答案），固定 4 个仓库文件、14 个 chunk、索引指纹和 k=5。标注是 Codex 根据段落逐题拟定，待独立人工复核。Recall、MRR、NDCG 以 42 条有答案查询为分母，跨文档条目按正确锚点覆盖计算。引用精度为返回片段命中标注锚点的比例。无答案指标为 6 条无答案查询中净空返回的比例。后两项是检索层指标。

| 方案 | Recall@5 | MRR | NDCG@5 | 引用精度 | 无答案返回空 | P50 / P95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| BM25-only | 97.6% | 0.937 | 0.945 | 22.1% | 33.3% | 0.176 / 0.286 |
| 哈希 Dense-only | 91.7% | 0.855 | 0.859 | 27.4% | 16.7% | 0.310 / 0.474 |
| BM25 + 哈希 Dense（RRF） | 96.4% | 0.901 | 0.913 | 21.0% | 16.7% | 0.594 / 0.789 |

哈希实验结果见 [指标](evidence/rag-hash/metrics.json)、[逐条 JSON](evidence/rag-hash/queries.json) 和 [逐条 CSV](evidence/rag-hash/queries.csv)。BM25 比哈希混合检索有更高的 Recall@5、MRR、NDCG 和无答案表现，因此作为离线默认。g08「废砖头 / 道路底层材料」在三种模式中均漏召。g45 上海补贴截止日、g47 标准精确限值等存在词面相关但证据不充分的片段，BM25 仍召回。Gateway 单独对这类明显要求现行来源的请求实施拒答，网络测试验证部分案例。需要人工确认片段对答案的支持关系，当前检索结果可用于相对比较。

### 真实语义权重

同一切分、查询、候选池和 k=5，通过真实本地 BGE 权重生成向量。重排使用多语言 mMARCO Cross-Encoder。评测采用 `faiss` 精确向量索引，运行期间只解析本地权重。模型仓库和修订号见 [权重清单](../eval/semantic-models.json)。

| 方案 | Recall@5 | MRR | NDCG@5 | 引用精度 | 无答案返回空 | P50 / P95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| BM25-only | 97.6% | 0.937 | 0.945 | 22.1% | 33.3% | 0.20 / 0.29 |
| BGE Dense-only | 96.4% | 0.909 | 0.913 | 28.6% | 33.3% | 42.81 / 53.41 |
| BM25 + BGE（RRF） | 100.0% | 0.958 | 0.967 | 21.9% | 33.3% | 42.90 / 48.32 |
| BM25 + BGE + Cross-Encoder | 100.0% | 0.976 | 0.980 | 21.5% | 33.3% | 2793.90 / 9411.04 |

同一 BGE 运行中，RRF 使 Recall@5 从 BM25 的 97.6% 变为 100.0%。重排令 NDCG@5 从 0.967 升至 0.980，CPU 检索 P95 从 48 ms 增至约 9.4 秒，超过当前默认 8 秒节点超时，因此重排保持可选。四种方案的无答案返回空均只有 2/6。语义及重排结果见 [指标](evidence/rag-semantic-faiss/metrics.json)、[逐条 JSON](evidence/rag-semantic-faiss/queries.json) 和 [逐条 CSV](evidence/rag-semantic-faiss/queries.csv)。评测所用阈值来自当前配置，未用独立验证集校准。

在独立 Python 3.12.11 环境可执行以下命令。下载步骤只访问公开权重。

```bash
python -m pip install -r requirements-semantic.lock
python -m eval.download_semantic --directory eval-results/weights
export HF_HUB_OFFLINE=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
export RAG_EMBEDDING_PATH="$PWD/eval-results/weights/embedding"
export RAG_RERANKER_PATH="$PWD/eval-results/weights/reranker"
python -m eval.rag --output eval-results/rag-semantic \
  --embedding-label BAAI/bge-small-zh-v1.5@7999e1d3359715c523056ef9478215996d62a620 \
  --reranker-label cross-encoder/mmarco-mMiniLMv2-L12-H384-v1@1427fd652930e4ba29e8149678df786c240d8825
```

## 编排、记忆与路由

同一综合任务以同一 7 节点执行，每个启用节点增加 35 ms 的可控异步等待，模型桩另带 25 ms。串行与并行分别 20 次、交替执行。首图事件从调用 LangGraph 到首个节点事件计时。RSS 为进程抽样，CPU 为整个评测进程的每任务差分。

| 拓扑 | 墙钟 P50 / P95 ms | 首图事件 P50 / P95 ms | 完成率 / 部分失败率 | CPU ms 均值 | RSS 峰值抽样 MiB |
| --- | ---: | ---: | ---: | ---: | ---: |
| 串行 | 356.7 / 358.4 | 2.65 / 3.34 | 100% / 0% | 39.1 | 91.6 |
| 并行 | 263.3 / 267.3 | 2.68 / 3.02 | 100% / 0% | 25.0 | 91.6 |

以上为受控模拟性能。故障注入、取消与代理心跳另通过真实本机网络用例。4 组记忆样本的召回正确率、压缩后关键事实保持率和隔离通过率均为 4/4，上下文估算为每组 529 token。测试覆盖过期事实、错误召回和拒绝跨用户会话访问。估算口径为 UTF-8 字节数。

固定 6 个路由任务，全量高能力模型策略与混合策略的桩调用次数为 **11 对 6**，估算输入/输出 token 为 **9,666/1,301 对 8,376/741**，P50/P95 为 **78.1/140.3 对 46.0/56.0 ms**。两路均通过 6/6 结构场景，预期文档占返回引用均为 50%。测试用合成响应覆盖供应商错误、Schema 失败、备用模型、预算拒绝、缓存命中字段和费率计算。完整结果见 [逐任务与 trace](evidence/workflow-stub.json)。真实供应商生成质量、实际费用、缓存命中和线上的性能改善均为 **not_verified**。Stub 模式费用留空。可用 `python -m eval.workflow --live --output <path>` 在显式 live 设置、凭据与限额就绪后验证本项目的公开任务集。

## 复现命令

```bash
python -m pytest -q
python -m eval.network_smoke . --samples 10
python -m eval.rag --output eval-results/rag
python -m eval.workflow --output eval-results/workflow.json
```

浏览器测试需要 Playwright 1.55.0 及本机 Edge，并设置 `RUN_BROWSER_E2E=1` 后运行 `python -m pytest -q tests/test_browser.py`。只渲染基线可运行 `python -m eval.network_smoke <baseline-checkout> --browser-only`。两者沿用前端的公开 CDN 静态资产。部署限制与隐私边界见 [架构](architecture.md)。

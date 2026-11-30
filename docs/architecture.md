# 运行架构

Flask 处理业务和同源代理。Gateway 使用相同的 SQLite 路径，领域节点只读业务表。Agent 使用原有 `memory_store`，另外建 `agent_facts` 和 `agent_runs`。Gateway 的任务、模型和本地工具分别限并发，CPU / SQLite 工作在线程池执行，HTTP 模型调用使用异步客户端。单请求有整体截止时间，节点有独立超时。取消后已进入线程的只读任务仍占用工作位，直至返回。

```mermaid
flowchart LR
    Planner --> Material
    Planner --> Policy
    Material --> Carbon
    Material --> Market
    Carbon --> ESG
    Policy --> Report
    Market --> Report
    ESG --> Report
```

| 节点 | 依赖与输出 |
| --- | --- |
| Planner | 意图、必要的前序节点、可选查询重写、当前用户问句及局部会话上下文 |
| Material | 问句、明确吨数、固废知识片段 |
| Carbon | Material 的适用吨数、演示公式和方法学片段 |
| Market | Material 分类、SQLite 产品和项目的确定性排序 |
| ESG | Carbon 演示估算、SQLite 汇总及 ESG 片段 |
| Policy | Planner 的查询，检索政策摘要 |
| Report | 全部分支结果、确定性摘要，以及可选的公开证据综合 |

### SSE、状态和中断

首帧为 `request`，随后可能交错出现 `node`、`tool`、`evidence`、`heartbeat` 和 `text_delta`。终止帧为 `completed` 或 `error`。每帧有 `request_id`、`trace_id` 和递增 `seq`。`completed.result.status=partial` 包含失败环节；无可用结果的失败返回 502 或 SSE `error`。文本帧是结果验证后的应用输出切片，模型生成期间仍会广播节点和心跳。浏览器通过 AbortController 断开连接，Flask 在写入时感知断连并关闭上游。反向代理应关闭 SSE 缓冲、压缩和缓存。

用 `Idempotency-Key` 头或请求体 `request_id` 启用可重试提交。同作用域、同键、同内容的已完成请求在 24 小时内读取记录而不增写记忆；执行中或键内容冲突时返回 409。租约、结果与会话写入在 SQLite 中通过比较租约和事务保障。`AGENT_WORKFLOW_SERIAL=1` 可切换串行拓扑。LangGraph 0.6.6 使用进程内 CarbonState 和显式整任务恢复边界。进程中止后，可在租约过期时使用同一键重跑。SQLite 中未提交的结果不会留下聊天记录。已发出的供应商请求可能计费，重跑可能再次调用模型。发布事务成功后即视为完成，即使客户端已经断开。

### 检索和记忆

- Markdown 按标题和章节切分，优先在段落、换行和标点处分窗。默认 350 字符和 48 字符重叠。片段含源路径、章节、稳定 ID 和版本。未注明发布日期保留为空，现有语料均为待核验仓库摘要。文件清单缺失时按私人资料处理。
- BM25 采用汉字二元组和独立英文/数字词项。FAISS 按归一化向量内积过滤，RRF 用 rank 常数 60，可使用本地 Cross-Encoder 对融合候选重排。`RAG_MODE` 支持 `bm25`、`dense`、`hybrid`、`hybrid_rerank`。哈希向量是词面指纹，离线默认 BM25。FAISS 不可加载时使用旧版的 NumPy 精确搜索，也可用 `RAG_VECTOR_INDEX=numpy` 显式选择。健康和评测输出标明实际向量索引。安装 `agent/requirements-semantic.txt` 后将模型和重排权重目录显式设为 `RAG_EMBEDDING_PATH` / `RAG_RERANKER_PATH`。加载仅访问本地文件。无匹配时明确返回证据不足。涉及部分时效性、证书和精确限值诉求时，当前摘要直接拒答。
- CarbonState 保存任务内结构化结果。会话级上下文优先放用户确认的事实、近期轮次，再从 80 条候选中以同一 Embedding 和 FAISS 召回历史用户陈述。旧向量保留兼容但不复用，以免不同维度或模型混用。预算采用 UTF-8 字节估算，可追溯的文档引用与记忆分开。旧历史仍可读。历史召回只使用时间窗内可解析且去重的用户原话。当前输入优先；对明确接续问句，已确认的 `混凝土吨数` 优先于旧陈述。
- 事实写入需要 `confirmed:true`，创建版本为 0，更新携带当前 `expected_version`，写入同值保持版本。有效期 1–365 天，过期不参与上下文。可以逐条删除，也可用历史 DELETE 清空会话。事实维护通过 API 完成。旧客户端在演示模式按随机会话 ID 隔离。
- 受控部署通过环境变量 `AGENT_USERS_JSON` 提供 `{用户标识:Bearer 密钥}`，同一会话号对不同用户映射到不同空间。凭据由调用者或可信前置代理提供，页面本身无账号管理。配置认证后旧匿名历史仍存在原命名空间。旧业务应用沿用原访问控制，不应直接暴露到公网。生产入口应限制请求体、去掉访问日志的查询参数并通过 TLS 转发。

### 真模型与追踪

`AGENT_LLM_MODE=offline` 为默认；`stub` 提供可控延迟。真实模型使用 `live`、本次请求 `allow_remote:true`、服务端 `DEEPSEEK_API_KEY`、模型名称和有上限的预算。网页默认离线；项目分析不会把数据库项目内容发给供应商。综合报告只向远端传本次显式授权的问句和可公开证据。私有知识文件、历史、已确认事实、数据库行保持在本地。`AGENT_QUERY_REWRITE=1` 启用可选重写。简单意图用规则，未命中的分类和重写走小模型，带证据的复杂综合走高能力模型。`AGENT_BACKUP_MODEL` 可选，服务端对短暂故障/无效结构限次重试并添加抖动。失败时只展示可核对的本地结果，并标记降级。

`AGENT_RATES_JSON` 中每个模型需要 `as_of`（ISO 日期）、`input_per_million`、`output_per_million`（美元/百万 token），可带 `cached_per_million`。须设置 `AGENT_LIVE_REQUEST_USD`、`AGENT_LIVE_PROCESS_USD`、`AGENT_LIVE_PROCESS_CALLS`。开始前以输入上界和输出额度预留费用。供应商可能对取消或重试计费，未返回用量的调用保留估算额度。多进程预算相互独立。进程重启清零累计额度。需要租户级硬结算上限时使用供应商额度或部署侧共享限额。

Gateway 输出无内容的 `agent_trace` JSON 日志，包含 trace/请求、节点结果、耗时、路由原因、调用次数、供应商 token、可选缓存命中 token、按配置估算费用和费率日期。固定 system prompt 前缀适配供应商缓存，读取具名字段，缺指标返回空值。与真实供应商的缓存命中仍待验收。详见 [DeepSeek Context Caching](https://api-docs.deepseek.com/guides/kv_cache/)。

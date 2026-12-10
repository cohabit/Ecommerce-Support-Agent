# 系统架构设计规格（Architecture Design）

| 元数据项 | 规格定义 |
| --- | --- |
| **文档编号** | `ARCH-01` |
| **代码状态 (`code_status`)** | `planned` |
| **证据状态 (`evidence_status`)** | `PENDING_RUN`（`scope=offline-code-baseline`）；`TARGET_NOT_RUN`（`online/production`） |
| **所属项目** | `Ecommerce-Support-Agent`（电商智能客服与运营 Agent 系统） |
| **关联规格** | [主规格](../specification.md) \| [验收标准](../acceptance_criteria.md) \| [追溯说明](../traceability.md) \| [数据与部署](data_and_deployment.md) \| [护栏与运行引擎](../capabilities/04_guardrails_and_runtime.md) \| [持久化、API 与工作台](../capabilities/05_persistence_api_and_workbench.md) \| [仓库地图](../../AGENTS.md) |

---

## 1. 分层架构设计

`Ecommerce-Support-Agent` 采用**“展示层物理隔离 + 单一 API 网关 + 自研轻量可控多 Agent 编排核心 + 单写入者 WAL 持久化”**的四层架构，完全使用 Pure Python 3.11+ 构建，不依赖外部低代码可视化编排平台：

```mermaid
flowchart TD
    subgraph UI["展示层 (Streamlit 双栏工作台)"]
        CHAT_UI["买家对话端"]
        TRACE_UI["Agent 调试与 Trace 面板"]
        OPS_UI["运营工单审核切换页"]
        API_CLI["ApiClient (httpx)"]
        CHAT_UI --> API_CLI
        TRACE_UI --> API_CLI
        OPS_UI --> API_CLI
    end

    subgraph API["API 网关与鉴权幂等层 (FastAPI + Uvicorn 单 Worker + Pydantic v2)"]
        ROUTER["9 个 /api/v1/* REST 路由"]
        AUTH["鉴权中间件 (X-Customer-Id / X-Operator-Token)"]
        IDEMP["request_id 幂等校验与回放"]
        ROUTER --> AUTH
        ROUTER --> IDEMP
    end

    subgraph CORE["自研轻量可控多 Agent 编排层"]
        GUARD["双层安全护栏 (SafetyInjection + Relevance + PIIRedactor)"]
        ORCH["编排引擎与有界循环 (<=4 工具 / <=6 步)"]
        BB["8 槽位上下文黑板 (ContextBlackboard)"]
        AGENTS["5 个可控 Agent (Triage + 4 业务 Agent)"]
        TOOLS["7 个白名单业务工具"]
        LLM["LLMProvider (OpenAICompatible / DeterministicRule)"]
        GUARD --> ORCH
        ORCH <--> BB
        ORCH --> AGENTS
        AGENTS --> TOOLS
        AGENTS --> LLM
    end

    subgraph DATA["持久化与本地知识层"]
        LOCK["单写入者线程锁 + 事务边界"]
        SQLITE[("SQLite WAL (7 张核心表)")]
        KB[("data/policy_faq.json (BM25 + 关键词混合检索)")]
        LOCK --> SQLITE
        TOOLS --> LOCK
        TOOLS --> KB
        ORCH --> LOCK
    end

    API_CLI -- "HTTP/JSON (/api/v1/*)" --> ROUTER
    ROUTER --> GUARD
    ROUTER -- "只读/工单审核直通" --> LOCK
```

---

## 2. 5-Agent Handoff 拓扑与白名单工具边界

系统收敛为 **5 个职责正交的 Agent** 与 **7 个白名单工具**。`triage_agent` 承担首轮分诊、跨领域意图切换（Handoff）与兜底收敛协调；4 个业务 Agent 仅在其白名单工具子集内提案执行，所有工具均校验 `X-Customer-Id` 属主与合法参数：

```mermaid
flowchart LR
    USER["用户输入 (已通过前置护栏)"] --> TRIAGE["triage_agent (分诊路由 / 槽位补齐 / 跨意图协调)"]

    TRIAGE -- "商品咨询 / 规格对比" --> PROD["product_agent (工具: search_products, get_product_detail)"]
    TRIAGE -- "查单 / 物流轨迹" --> ORDER["order_logistics_agent (工具: lookup_order, get_logistics_trace)"]
    TRIAGE -- "退换货 / 维修 / 补发 / 工单查询" --> AFTER["after_sales_agent (工具: lookup_order, create_service_ticket, query_ticket_status)"]
    TRIAGE -- "售后/运费/发票/平台规则" --> FAQ["policy_faq_agent (工具: search_policy_faq)"]

    PROD -- "意图切换 (如转买后查单)" --> TRIAGE
    ORDER -- "转人工售后诉求" --> TRIAGE
    AFTER -- "需先核对政策条款" --> TRIAGE
    FAQ -- "明确申请售后或查单" --> TRIAGE
```

### 5-Agent 职责与工具授权矩阵

| Agent 标识 | 核心职责 | 允许调用的白名单工具 | 读写上下文槽位重点 |
| --- | --- | --- | --- |
| `triage_agent` | 识别意图、维护 8 槽位黑板、多轮缺槽追问、发起 Handoff | 无（仅做路由、槽位提取与交接协调） | `pending_intent`, 全部 8 槽位汇总 |
| `product_agent` | 商品关键词/类目检索、库存状态与卖点/参数对比 | `search_products`, `get_product_detail` | `active_sku_id`, `pending_intent` |
| `order_logistics_agent` | 订单属主校验、订单明细及物流节点追踪 | `lookup_order`, `get_logistics_trace` | `active_order_no`, `customer_name`, `phone_last4` |
| `after_sales_agent` | 校验订单状态与描述完整性、创建待审售后工单与查进度 | `lookup_order`, `create_service_ticket`, `query_ticket_status` | `active_order_no`, `ticket_type`, `issue_summary`, `contact_info` |
| `policy_faq_agent` | 本地政策知识库 BM25+关键词检索与有据引用作答 | `search_policy_faq` | `pending_intent` |

---

## 3. 单轮 `POST /api/v1/chat` 端到端时序

以下时序图展示从买家发起对话请求到 SQLite WAL 单事务原子落库的完整执行路径（包含幂等命中、前置护栏短路、模型降级回退与 PII 脱敏）：

```mermaid
sequenceDiagram
    autonumber
    participant UI as "Streamlit / 客户端"
    participant API as "FastAPI /api/v1/chat"
    participant Auth as "鉴权与 Idempotency"
    participant Guard as "双层护栏 & PIIRedactor"
    participant Orch as "编排引擎 & ContextBlackboard"
    participant Agent as "Triage / 业务 Agent"
    participant LLM as "LLMProvider (在线/离线)"
    participant Tool as "7 白名单工具"
    participant DB as "SQLite WAL (单写入者)"

    UI->>API: POST /api/v1/chat (X-Customer-Id, request_id[必填], message)
    API->>Auth: 阶段1(短只读): 校验 X-Customer-Id 与会话属主
    Auth->>DB: 查询 idempotency_records (scope_key, request_id)
    alt 幂等命中且 payload_sha256 一致
        DB-->>API: 返回缓存 response_json
        API-->>UI: 200 OK (零重复写入)
    else 幂等命中但 payload_sha256 冲突
        API-->>UI: 409 Conflict
    else 新请求
        API->>DB: 读取会话状态与 8 槽位黑板后立即释放 DB 会话
        Note over Orch,Tool: 阶段2(纯内存编排与短只读工具，零写锁持有)
        API->>Guard: 执行 SafetyInjectionGuardrail 与 RelevanceGuardrail
        alt 护栏拦截 (passed=false)
            Guard-->>Orch: 短路并生成 guardrail_check 事件与拒答话术
        else 护栏放行
            loop 预算约束: steps <= 6 且 tools <= 4
                Orch->>Agent: 分发当前 Agent 与脱敏槽位快照(零明文 PII)
                Agent->>LLM: 请求决策提案 (timeout<=15s, retries<=2)
                alt 在线模型超时或异常
                    LLM-->>Agent: 自动降级 DeterministicRuleProvider (degraded=true)
                end
                alt 提案为 handoff
                    Agent-->>Orch: 切换 current_agent 并更新槽位 (context_update)
                else 提案为 tool_call
                    Orch->>Tool: 白名单与属主校验后执行工具
                    Tool->>DB: 短只读查询或内存中校验暂存 PendingTicketDraft
                    Tool-->>Orch: 返回结构化结果 (tool_output)
                else 提案为 final_reply
                    Agent-->>Orch: 输出原始候选回复
                end
            end
        end
        Orch->>Guard: PIIRedactor 脱敏回复、消息与事件内容
        Note over Orch,DB: 阶段3(单次短原子写事务 <20ms)
        Orch->>DB: 原子提交 (service_tickets[若有], conversations, chat_messages, agent_events, idempotency_records)
        DB-->>API: 提交成功
        API-->>UI: 200 OK (reply, current_agent, context_slots, degraded)
    end
```

---

## 4. 模块依赖矩阵与架构红线

为防止层级腐化与双份状态源，系统强制执行以下依赖矩阵（对应静态 AST 检查门禁）：

| 代码模块层 | 典型职责 | 允许依赖的内部层 | **严禁依赖（红线）** |
| --- | --- | --- | --- |
| `ui/` (`workbench`) | Streamlit 双栏交互界面、工单审核表单 | `ApiClient` (`httpx`), 标准库 | `db/`, `runtime/`, `agents/`, `tools/`, `guardrails/`, `sqlalchemy`, `sqlite3` (**AST 违规必须为 0**) |
| `api/` (`server`, `schemas`) | FastAPI 路由、Pydantic v2 DTO、异常映射 | `auth/`, `runtime/`, `guardrails/`, `db/` | `ui/` |
| `auth/` | `X-Customer-Id` / `X-Operator-Token` 与幂等指纹校验 | `db/` (只读/幂等记录), 标准库 | `ui/`, `agents/`, `llm/` |
| `guardrails/` | `SafetyInjectionGuardrail`, `RelevanceGuardrail`, `PIIRedactor` | 标准库, 数据正则/词表 | `api/` (`fastapi`), `ui/` (`streamlit`), `db/` |
| `runtime/` | `Orchestrator`, `ContextBlackboard`, `LLMProvider`, 有界循环 | `agents/`, `tools/`, `guardrails/`, `db/` | `api/` (`fastapi`), `ui/` (`streamlit`) |
| `agents/` | 5 个 Agent 提示词配置、Handoff 规则与提案逻辑 | `tools/` (Schema 声明), `guardrails/` | `api/` (`fastapi`), `ui/` (`streamlit`), 直接写 `db/` |
| `tools/` | 7 个白名单工具实现与输入/属主校验 | `db/` (Session), `knowledge/` | `api/` (`fastapi`), `ui/` (`streamlit`), `agents/` |
| `knowledge/` | `data/policy_faq.json` 加载、BM25 + 关键词检索 | 标准库 / 轻量分词与打分 | `api/`, `ui/`, `db/` |
| `db/` (`models`, `persistence`) | SQLAlchemy 2.x 7 张表 ORM、WAL 初始化、单写入者锁 | `sqlalchemy`, `sqlite3` | `api/`, `ui/`, `agents/`, `runtime/` |

---

## 5. 事务提交与 LLM / DB 故障降级策略

### 5.1 事务提交边界（三阶段短事务，严禁写锁跨越 LLM 调用）

1. **只读查询端点**（`/products`, `/orders/{order_no}`, `/history`, `/trace`, `/ops/tickets`）：开启短只读 Session，不获取单写入者写锁，不阻塞并发读取（得益于 SQLite `WAL` 读写不互斥特性）。
2. **对话写入三阶段事务**（`POST /api/v1/chat`）：
   - **阶段 1（短只读加载）**：校验 `X-Customer-Id`、检查 `idempotency_records`（`chat:{customer_id}:{conversation_id}` 或 `chat:{customer_id}:__new__`）并加载会话黑板后立即关闭 DB 会话。
   - **阶段 2（纯内存编排与只读工具，零写锁持有）**：执行护栏、`LLMProvider`（在线可能耗时至 15 秒）与只读工具查询；若触发 `create_service_ticket`，仅校验订单归属并在内存中暂存 `PendingTicketDraft`，**绝不开启 SQLite 写事务或持有写锁**。
   - **阶段 3（单次短原子提交 `< 20 ms`）**：回复生成与 `PIIRedactor` 完成后，获取单写入者锁开启唯一短写事务，将 `service_tickets`（如有草稿）、`conversations`、`chat_messages`、`agent_events` 与 `idempotency_records` 一次性 `COMMIT`。若中途发生异常则全部 `ROLLBACK`，彻底避免“工单已建但无聊天记录”或“LLM 阻塞 SQLite 写锁”。
3. **运营审核事务**（`POST /api/v1/ops/tickets/{ticket_no}/review`）：在短写锁内校验 `idempotency_records` 与工单当前状态（严格仅允许 `PENDING_REVIEW -> APPROVED/REJECTED` 与 `APPROVED -> RESOLVED`，禁止 `PENDING_REVIEW -> RESOLVED`），服务端由 `X-Operator-Token` 派生 `reviewed_by` 并同步向 `agent_events` 写入 `ops_review` 审计事件及 `idempotency_records`。

### 5.2 LLM 与 DB 故障降级流程

| 故障类型 | 触发条件 | 系统处理与降级动作 | 外部可观测表现 |
| --- | --- | --- | --- |
| 在线 LLM 超时 / 网络中断 | 单次调用 `> 15 s` 且重试 `<= 2` 次均失败 | 捕获异常，记录失败原因，切换 `DeterministicRuleProvider` 继续完成工具提案与回复 | HTTP `200 OK`，`degraded=true`，`agent_events` 含降级标识 |
| 在线 LLM 返回非法格式 / 越界工具 | JSON 解析失败、工具不在 7 个白名单内或试图越权 Handoff | 丢弃非法提案，回退 `DeterministicRuleProvider` 安全兜底 | HTTP `200 OK`，`degraded=true`，`0` 越权工具执行 |
| SQLite 瞬时锁等待 | 并发写竞争在 `busy_timeout=5000ms` 内恢复 | 事务正常排队完成并提交 | 正常响应，`latency_ms` 体现等待时长 |
| SQLite 磁盘故障 / 持久写入异常 | `OperationalError` / 磁盘只读或完整性异常 | 立即执行 `ROLLBACK`，记录结构化脱敏错误日志（不含 PII 或路径堆栈） | 返回 HTTP `503 Service Unavailable`（`error_code="STORAGE_UNAVAILABLE"`），`/ready` 探针标记 `ready=false` |

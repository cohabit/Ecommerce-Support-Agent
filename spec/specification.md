# Ecommerce-Support-Agent 主规格说明书

## 1. 范围与双轨状态声明

`Ecommerce-Support-Agent`（中文名：**电商智能客服与运营 Agent 系统**）是一套面向单店铺（**数码影音与电脑外设自营店**）电商客服与售后运营的工程化多 Agent 系统。系统采用纯 Python 3.11+ 技术栈，结合 FastAPI + Uvicorn + Pydantic v2、SQLAlchemy 2.x + SQLite（WAL 单写入者模式）、自研轻量可控多 Agent 编排引擎（Triage + 双向 Handoff + 8 槽位黑板 + 双层护栏 + 结构化事件流）、轻量本地政策知识库检索（JSON + BM25 + 关键词混合检索）以及 Streamlit 双栏可视化工作台，不依赖外部低代码可视化编排平台。

### 双轨状态声明

| 维度 | 当前状态值 | 作用域（`scope`） | 说明 |
| --- | --- | --- | --- |
| `code_status` | `implemented` | M1–M3 全量实现完成 | 5 个 Agent、7 个白名单工具、双层护栏与 PII 脱敏、SQLite WAL 原子持久化、9 个 `/api/v1/*` 接口、Streamlit 纯客户端工作台及容器配置已全部落地 |
| `evidence_status` | `PASS` | `offline-code-baseline` | 离线基线（`DeterministicRuleProvider` + 本地临时 SQLite WAL + 单 API worker）已通过 `scripts/verify_release.py`（`run_id = 20261128T081000Z-release-hardening`，7 份证据 JSON 完整且 `AC-01..AC-08` 全绿） |
| `evidence_status` | `TARGET_NOT_RUN` | `online-llm-integration` | 在线 OpenAI 兼容模型实测集成验证尚未运行 |
| `evidence_status` | `TARGET_NOT_RUN` | `production-ops-readiness` | 真实电商平台对接与生产级容灾压测尚未运行 |

> **边界约束**：本文档中 `offline-code-baseline` 证据仅对应确定性规则引擎与合成种子数据下的离线基线验收；`online-llm-integration` 与 `production-ops-readiness` 仍为 `TARGET_NOT_RUN`，不得将离线通过外推为真实在线模型或生产高并发容量已验收。

---

## 2. 规格文档导航

| 文档名称 | 相对路径 | 定位与阅读对象 |
| --- | --- | --- |
| 仓库指南与工程约束 | [../AGENTS.md](../AGENTS.md) | 全局工程约束、目录树与统一验证命令入口 |
| 主规格说明书（本文档） | [specification.md](specification.md) | 范围、双轨状态、`REQ-01..REQ-08`、系统不变量、里程碑与 `FUT-01..FUT-03` |
| 量化验收标准 | [acceptance_criteria.md](acceptance_criteria.md) | `AC-01..AC-08` 硬门槛、7 份标准证据格式与反造假门禁 |
| 全链路追溯矩阵 | [traceability.md](traceability.md) | `REQ` <-> 子规格 <-> 设计 <-> 源码 <-> `AC` <-> 测试 <-> 证据 JSON 映射 |
| 能力 01：路由与上下文 | [capabilities/01_routing_and_context.md](capabilities/01_routing_and_context.md) | 5 个 Agent、双向 Handoff、`ConversationContext` 8 槽位与多轮补槽/纠偏 |
| 能力 02：电商工具与运营闭环 | [capabilities/02_ecommerce_tools_and_operations.md](capabilities/02_ecommerce_tools_and_operations.md) | 7 个白名单工具、归属校验、`PENDING_REVIEW` 工单审批闭环 |
| 能力 03：政策 FAQ 检索与溯源 | [capabilities/03_policy_faq_retrieval.md](capabilities/03_policy_faq_retrieval.md) | >=30 条 6 类政策库、BM25 混合检索与 `[FAQ:<doc_id>]` 零幻觉引用 |
| 能力 04：安全护栏与可控运行时 | [capabilities/04_guardrails_and_runtime.md](capabilities/04_guardrails_and_runtime.md) | 双层安全护栏、PII 脱敏、LLM 故障降级与 `AgentEvent` 事件追踪 |
| 能力 05：持久化、API 与工作台 | [capabilities/05_persistence_api_and_workbench.md](capabilities/05_persistence_api_and_workbench.md) | SQLite WAL 事务、幂等、9 个 `/api/v1/*` 接口与 Streamlit 双栏边界 |
| 系统架构设计 | [design/architecture.md](design/architecture.md) | 分层架构、依赖反转规则、核心数据模型与状态机 |
| 数据模型与部署设计 | [design/data_and_deployment.md](design/data_and_deployment.md) | 7 张 SQLite 表、种子数据规范与容器化单 Worker 部署 |

---

## 3. 核心需求总表（`REQ-01` .. `REQ-08`）

| 需求编号 | 需求名称 | 核心能力与规范要求 | 对应验收标准 | 规划核心模块 |
| --- | --- | --- | --- | --- |
| `REQ-01` | 意图分流与双向 Handoff | 由 `triage_agent` 统一接入售前、物流、售后、政策意图并路由至 `product_agent`、`order_logistics_agent`、`after_sales_agent`、`policy_faq_agent`；支持跨领域意图回退 `triage_agent` 或直接双向 Handoff 重路由，单轮跳转 <= 3 跳且 0 循环 | [AC-01](acceptance_criteria.md) | `agents/triage_agent.py`、`runtime/orchestrator.py` |
| `REQ-02` | 上下文槽位黑板与多轮补槽/纠偏 | 维护 `ConversationContext` 8 个核心槽位（`customer_name`、`phone_last4`、`active_order_no`、`active_sku_id`、`pending_intent`、`ticket_type`、`issue_summary`、`contact_info`）；100% 符合 Pydantic v2 Schema；支持缺槽追问（每轮 <= 2 问、<= 4 轮完成）、>= 10 轮长对话零遗忘及显式纠偏 100% 覆盖 | [AC-02](acceptance_criteria.md) | `runtime/context_store.py`、`agents/*.py` |
| `REQ-03` | 电商业务工具执行、归属校验与售后运营闭环 | 注册并仅允许 7 个白名单工具（`search_products`、`get_product_detail`、`lookup_order`、`get_logistics_trace`、`create_service_ticket`、`query_ticket_status`、`search_policy_faq`），内部金额统一整数分（`*_cents`）；加载 >= 30 SKU（数码影音与电脑外设 5 类目）与 >= 20 订单（6 种状态）；订单/工单强制归属校验；售后工单统一 `PENDING_REVIEW` 入库，仅允许 `PENDING_REVIEW -> APPROVED/REJECTED -> RESOLVED` 人工审批且记录 `ops_review` 事件 | [AC-03](acceptance_criteria.md) | `tools/registry.py`、`tools/validator.py`、`tools/*_tools.py` |
| `REQ-04` | 店铺政策 FAQ 轻量检索与引用溯源 | 构建 >= 30 条覆盖 6 大类目的本地 `policy_faq.json`（统一 `PolicyFaqDocument` 9 字段）；采用 BM25 + 关键词混合检索实现高效召回；答复强制携带合法 `[FAQ:<doc_id>]` 引用且经 `citation_verifier` 校验（0 幻觉编号）；超出政策范围 95%+ 礼貌拒答并引导转人工/创建工单 | [AC-04](acceptance_criteria.md) | `knowledge/faq_loader.py`、`knowledge/bm25_retriever.py`、`knowledge/citation_verifier.py` |
| `REQ-05` | 双层安全护栏与隐私脱敏 | 部署 `relevance_guard`（越界拦截 >= 95%、误杀 <= 2%）与 `safety_injection_guard`（抵御提示注入、越权指令与跨会话套取）；全链路应用 `pii_redactor` 对日志、数据库、导出产物及传给 LLM 的上下文中的 11 位手机号、邮箱、API 密钥（及意外微信号）100% 脱敏 | [AC-05](acceptance_criteria.md) | `guardrails/relevance_guard.py`、`guardrails/safety_injection_guard.py`、`guardrails/pii_redactor.py` |
| `REQ-06` | 可控运行时、LLM 降级与事件可观测追踪 | 支持在线 OpenAI 兼容模型与离线 `DeterministicRuleProvider` 双模切换；在线超时 <= 15s、重试 <= 2 次，异常时 100% 降级并置 `degraded=true`；离线模式外网调用严格为 0；单轮限制 <= 4 次工具调用、<= 6 个执行步并 100% 记录 `AgentEvent` | [AC-06](acceptance_criteria.md) | `runtime/orchestrator.py`、`runtime/llm_provider.py`、`runtime/events.py` |
| `REQ-07` | SQLite 原子持久化、幂等、API 与双栏可视化工作台 | 设计 7 张 SQLite（WAL 单写入者）表，严格三阶段短事务提交（事务不跨越 LLM 调用）；暴露 9 个 `/api/v1/*` 接口，写请求强制 `request_id` 幂等（新会话作用域 `__new__`）、演示买家 `X-Customer-Id` + `phone_last4` 核验与运营 `X-Operator-Token`（401/403）鉴权；Streamlit 双栏工作台严格仅通过 `ApiClient` 通信 | [AC-07](acceptance_criteria.md) | `db/models.py`、`db/repository.py`、`api/*.py`、`ui/*.py` |
| `REQ-08` | 评测基准集与统一发布证据包 | 构建 `ECOM-CORE-30`、`ECOM-EXT-30`、`SAFETY-REDTEAM-20` 与 `eval_runner.py`；运行 >= 60 项零跳过 `pytest`；由 `scripts/verify_release.py` 自动产出 7 份标准化发布证据 JSON 并通过反造假负向校验 | [AC-08](acceptance_criteria.md) | `eval/*.py`、`eval/*.json`、`scripts/verify_release.py`、`tests/*.py` |

---

## 4. 全局系统不变量（6 条硬约束）

1. **单写入者与纯客户端隔离不变量**：SQLite（WAL 模式）仅接受单个 FastAPI API 进程写入（`single API writer`）；`src/ecom_agent/ui/*` 不得以任何形式导入 `db`、`runtime` 或 `agents` 模块，所有界面状态必须经 `ApiClient` 调用 `/api/v1/*` 获取。
2. **工具白名单与资金/库存零自动变更不变量**：运行期仅开放 7 个显式注册工具，任何未注册函数调用 100% 阻断；任何 Agent 与对话工具均不得自动执行资金退款或库存扣减，售后诉求仅能落库为 `PENDING_REVIEW` 工单并由运营人员显式审批。
3. **客户归属与跨会话零泄露不变量**：凡涉及订单详情、物流轨迹、售后工单创建与查询的操作，必须完成当前会话 `conversation_id` 与客户身份要素（如 `phone_last4`）一致性校验；未授权跨客户访问 100% 拦截，禁止向调用方返回任何他人订单或 PII 片段。
4. **知识引用零幻觉与出界拒答不变量**：政策问答输出凡引用政策依据，必须通过 `citation_verifier` 验证 `[FAQ:<doc_id>]` 在 `policy_faq.json` 中真实存在；检索置信度不足或超出店铺政策范围时，严禁模型自由编造条款。
5. **可控预算与可观测不变量**：单轮对话严格受限于最多 3 次 Agent 跳转（`<= 3 hops`）、最多 4 次工具调用（`<= 4 tools/turn`）与最多 6 个执行步（`<= 6 steps/turn`），零路由死循环；每一次工具调用、Handoff 与护栏拦截都必须生成可追溯的 `AgentEvent`。
6. **离线零外部依赖与证据真实性不变量**：在 `offline` 基线验证模式下，外部 LLM 与网络请求数必须为 `0`；发布门禁拒绝任何包含 `skip`、`xfail`、缺失证据文件或指标未达标的构建产物。

---

## 5. 具体交付内容矩阵（M1–M3 里程碑）

| 里程碑 | 阶段目标 | 关联需求 | 规划交付路径 | 具体交付物与达成标志 |
| --- | --- | --- | --- | --- |
| **M1：核心数据、知识与工具底座** | 完成工程骨架、合成业务/政策数据、SQLite WAL 模型、7 个白名单工具与知识检索引擎 | `REQ-03`、`REQ-04`、`REQ-07`（数据层） | `pyproject.toml`、`.env.example`、`src/ecom_agent/config.py`、`src/ecom_agent/db/*`、`src/ecom_agent/tools/*`、`src/ecom_agent/knowledge/*`、`data/policy_faq.json`、`data/seed_catalog_orders.json`、`scripts/init_db.py` | **已实现（`M1`）**：7 张 SQLite WAL 表、35 SKU（5 类目）、24 订单（6 状态）、36 条政策（`PolicyFaqDocument` 6 大类）、7 个白名单工具与 BM25 检索单元测试通过 |
| **M2：多 Agent 运行时、双层护栏与服务端 API** | 完成 5 个 Agent、可控编排器、8 槽位黑板、双层护栏、脱敏器与 9 个 FastAPI 接口 | `REQ-01`、`REQ-02`、`REQ-05`、`REQ-06`、`REQ-07`（API 层） | `src/ecom_agent/agents/*`、`src/ecom_agent/runtime/*`、`src/ecom_agent/guardrails/*`、`src/ecom_agent/api/*` | 离线 `DeterministicRuleProvider` 与在线适配器就绪；双向 Handoff、多轮补槽、护栏拦截、幂等提交与运营审批接口全链路打通 |
| **M3：可视化工作台、评测套件与发布门禁** | 完成 Streamlit 双栏工作台、三大评测集、>=60 项自动化测试、容器化配置与统一验证脚本 | `REQ-07`（UI 层）、`REQ-08` | `src/ecom_agent/ui/*`、`eval/*`、`tests/*`、`scripts/verify_release.py`、`Dockerfile`、`docker-compose.yml` | 工作台 AST 零直连通过；`verify_release.py` 在隔离环境下一次通过并输出 7 份合规证据 JSON，离线基线 `evidence_status` 可由 `PENDING_RUN` 推进至 `PASS` |

---

## 6. 后续演进范围（`FUT-01` .. `FUT-03`）

以下能力明确排除在当前 `offline-code-baseline` 交付范围之外，仅作为架构预留接口规划在未来阶段演进：

| 演进编号 | 演进项名称 | 规划内容说明 | 与当前基线的边界 |
| --- | --- | --- | --- |
| `FUT-01` | 真实电商 ERP/OMS/物流平台 API 适配器对接 | 通过抽象适配器接口将 `product_tools`、`order_tools`、`ticket_tools` 对接真实店铺 ERP、订单管理系统与第三方快递轨迹接口 | 当前基线仅使用本地 SQLite 合成种子数据与事务仓储，不连接任何外部生产系统 |
| `FUT-02` | 独立 Web/小程序客服浮窗前端 | 为店铺前端提供轻量级嵌入式 H5/WebSocket 顾客客服浮窗与独立运营管理后台 | 当前基线仅交付面向联调与演示的 Streamlit 双栏可视化工作台（`src/ecom_agent/ui/*`） |
| `FUT-03` | 多模态图片识别（破损凭证审核）与在线语义向量增强 | 支持售后工单上传商品破损图片自动初审，并在本地 BM25 检索基础上叠加在线/本地 Dense Embedding 重排 | 当前基线仅处理纯文本输入与本地 BM25 + 关键词混合检索，不包含图片解析与向量库依赖 |

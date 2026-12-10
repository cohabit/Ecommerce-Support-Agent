# CAP-05：持久化、REST API、双栏工作台与发布验证规格

| 元数据项 | 规格定义 |
| --- | --- |
| **文档编号** | `CAP-05` |
| **覆盖需求与验收项** | `REQ-07`、`REQ-08`、`AC-07`、`AC-08` |
| **代码状态 (`code_status`)** | `implemented` |
| **证据状态 (`evidence_status`)** | `PASS`（`scope=offline-code-baseline`, `run_id=20261128T081000Z-release-hardening`）；`TARGET_NOT_RUN`（`online/production`） |
| **所属项目** | `Ecommerce-Support-Agent`（电商智能客服与运营 Agent 系统） |
| **关联规格** | [主规格](../specification.md) \| [验收标准](../acceptance_criteria.md) \| [追溯说明](../traceability.md) \| [架构设计](../design/architecture.md) \| [数据与部署](../design/data_and_deployment.md) \| [护栏与运行引擎](04_guardrails_and_runtime.md) \| [仓库地图](../../AGENTS.md) |

---

## 1. 能力边界与核心原则

`CAP-05` 规定 `Ecommerce-Support-Agent` 的数据持久化边界、9 个 FastAPI REST 服务端点、Streamlit 双栏可视化工作台以及自动化发布门禁：

1. **单一真相源与单 API 写入者**：SQLite（开启 `WAL` 模式）由单一 FastAPI Uvicorn Worker 进程独占写入；Streamlit 工作台不持有可写业务状态，禁止直接读取或写入数据库文件。
2. **前后端物理隔离**：Streamlit 前端严格且仅通过 `ApiClient` 调用 `/api/v1/*` HTTP 接口；静态 AST 扫描验证 Streamlit 模块对 `db`、`runtime`、`agents` 等内部后端模块的直接导入数为 `0`。
3. **强制幂等与属主鉴权**：写入型接口（`POST /api/v1/chat` 与 `POST /api/v1/ops/tickets/{ticket_no}/review`）支持 `request_id` 幂等校验；买家接口校验 `X-Customer-Id` 归属，运营接口校验 `X-Operator-Token`。
4. **可重复自动化证据链**：离线基线验证由 `verify_release.py` 统一编排，强制检查 `>= 60` 条 `pytest` 用例、行/分支覆盖率、3 套评测集与 7 类证据产物，杜绝“跳过/零用例/旧产物”假通过。

---

## 2. SQLite WAL 单写入者持久化与重启恢复（`REQ-07` / `AC-07`）

### 2.1 单写入者事务模型

- **连接参数**：SQLite 引擎初始化必须启用 `PRAGMA journal_mode=WAL;`、`PRAGMA synchronous=NORMAL;`、`PRAGMA foreign_keys=ON;` 与 `PRAGMA busy_timeout=5000;`。
- **并发写保护**：API 层部署单进程单 Worker（`uvicorn --workers 1`），进程内写事务通过单写入者协调锁串行化提交，防止多进程竞争引发 `database is locked`。
- **三阶段短事务提交边界（严禁写锁跨越 LLM 网络调用）**：
  1. **阶段 1（短只读加载）**：完成鉴权、`idempotency_records` 命中检查并加载 `conversations` 与 8 槽位黑板后立即释放/关闭数据库会话；
  2. **阶段 2（纯内存编排与只读工具，零写锁持有）**：执行双层护栏、`LLMProvider` 推理（在线模式最长可达 15 秒）以及只读工具查询（每次使用独立短只读会话）；若触发 `create_service_ticket`，仅在内存中校验并暂存 `PendingTicketDraft`；
  3. **阶段 3（单次短原子写提交 `< 20 ms`）**：回复文本与事件经 `PIIRedactor` 清洗后，获取单写入者锁开启唯一短 SQLAlchemy 写事务，将 `service_tickets`（如有 `PendingTicketDraft`）、`conversations`、`chat_messages`、`agent_events` 与 `idempotency_records` 一次性 `COMMIT`；任一步持久化异常整体 `ROLLBACK`。

### 2.2 重启恢复一致性（`100%`）

系统进程重启后，新请求携带原有 `conversation_id` 与匹配 `X-Customer-Id` 时，必须 `100%` 恢复重启前全部状态：
- 当前激活 Agent（`conversations.current_agent`）；
- 8 个上下文槽位（`customer_name`, `phone_last4`, `active_order_no`, `active_sku_id`, `pending_intent`, `ticket_type`, `issue_summary`, `contact_info`）；
- 追问轮次计数（`followup_turns`）与历史消息列表；
- 已创建售后工单状态与 `idempotency_records` 幂等记录。

### 2.3 长对话分页一致性（`>= 40` 条消息 `0` 重复 / `0` 遗漏）

- `GET /api/v1/conversations/{conversation_id}/history` 采用确定性稳定排序 `ORDER BY turn_no ASC, id ASC` 配合 `limit`（默认 `20`，允许范围 `1..100`）与 `offset`（`>= 0`）。
- 响应体同时返回 `items`、`total`、`limit`、`offset` 与 `has_more`，确保 `>= 40` 条消息连续分页遍历后拼接结果与全量消息序列严格一致，`0` 重复、`0` 遗漏。

---

## 3. `request_id` 幂等协议与鉴权边界（`REQ-07` / `AC-07`）

### 3.1 `request_id` 强制幂等状态机

适用于 `POST /api/v1/chat` 与 `POST /api/v1/ops/tickets/{ticket_no}/review`（两个写接口均**强制必填** `request_id: str`，长度 `8..128` 字符；缺失或为空返回 HTTP `422`）：

- **作用域定义（`scope_key`）**：
  - 已有会话对话（传入 `conversation_id`）：`scope_key = "chat:{customer_id}:{conversation_id}"`
  - 新建会话对话（`conversation_id` 为空/`None`）：`scope_key = "chat:{customer_id}:__new__"`（首次执行创建会话并将含新 `conversation_id` 的完整响应落库；相同 `request_id` 与同载荷重试直接回放原 `conversation_id`，不重复创建会话）
  - 运营工单审批：`scope_key = "ticket_review:{ticket_no}"`
- **状态机规则**：
  1. **首次出现 `(scope_key, request_id)`**：计算规范化请求体 JSON 的 `payload_sha256`；执行业务逻辑并在阶段 3 短事务中将 `response_json` 与 `status_code` 写入 `idempotency_records`。
  2. **重复出现 `(scope_key, request_id)` 且 `payload_sha256` 一致**：不重复执行 LLM/工具/状态变更，直接回放持久化的 `status_code` 与 `response_json`（保证**仅产生 `1` 次业务写入**）。
  3. **重复出现 `(scope_key, request_id)` 但 `payload_sha256` 不一致**：立即拒绝并返回 HTTP **`409 Conflict`**（`error_code="IDEMPOTENCY_CONFLICT"`）。

### 3.2 身份与属主鉴权规则

| 请求身份头 / 参数 | 适用端点范围 | 校验规则与失败状态码 |
| --- | --- | --- |
| `X-Customer-Id` | `/chat`, `/history`, `/trace`（买家侧）, `/orders/{order_no}`（买家侧） | **演示/测试买家身份标识**（单店铺离线与演示基线使用；真实 SSO/令牌签发属后续扩展范围）。缺失或为空返回 `401 Unauthorized`；访问非本人 `customer_id` 所属的 `conversation_id` 或 `order_no` 返回 `403 Forbidden`（`0` 跨会话数据泄漏） |
| `phone_last4`（Query 必填） | `GET /api/v1/orders/{order_no}`（仅买家侧调用） | 买家侧查单必须同时校验 `order.customer_id == X-Customer-Id` **且** `order.phone_last4 == query.phone_last4`；缺参返回 `422`，不匹配或订单不存在统一返回 `403 Forbidden`（不泄露订单存在性或字段） |
| `X-Operator-Token` | `/ops/tickets`, `/ops/tickets/{ticket_no}/review`, 以及运营只读旁路 `/trace`、`/orders/{order_no}` | 缺失、为空或与服务端配置 `OPERATOR_TOKEN` 不匹配返回 `401 Unauthorized`；服务端根据令牌映射派生 `reviewed_by`（默认 `OPERATOR_ACTOR_ID="op_admin"`），不接受客户端自报身份；运营旁路查单无需 `phone_last4` |

---

## 4. 9 个 FastAPI `/api/v1/*` 端点详细规范

| # | 方法与路径 | 鉴权头 | 请求参数 / 请求体（Pydantic v2） | 成功响应与关键字段 | 异常状态码与 SLO |
| --- | --- | --- | --- | --- | --- |
| 1 | `GET /api/v1/health` | 无 | 无 | `200 OK`: `{"status": "ok", "service": "ecommerce-support-agent", "llm_mode": "..."}` | 离线 P95 `<= 50 ms` |
| 2 | `GET /api/v1/ready` | 无 | 无 | `200 OK`: `{"ready": true, "db_ok": true, "knowledge_loaded": true, "wal_mode": "wal", "storage_writable": true}` | 启动及就绪探测执行短事务回滚写探针；只读库/知识库未就绪返回 `503`（`storage_writable=false`） |
| 3 | `POST /api/v1/chat` | `X-Customer-Id` | Body: `conversation_id?`, `message` (非空), `request_id` (必填 `8..128` 字符) | `200 OK`: `conversation_id`, `turn_no`, `reply`, `current_agent`, `context_slots` (8 槽位脱敏视图), `degraded`, `guardrail_blocked`, `events_count`, `perf_summary?`, `last_created_ticket?` | `401` 缺头, `403` 跨会话, `409` 幂等冲突, `422` 校验失败, `503` 存储不可用（服务端记录带 `request_id` 脱敏日志）；离线规则模式 P95 `<= 300 ms` |
| 4 | `GET /api/v1/conversations/{conversation_id}/history` | `X-Customer-Id` | Query: `limit` (`1..100`, 默认 `20`), `offset` (`>=0`, 默认 `0`) | `200 OK`: `conversation_id`, `total`, `limit`, `offset`, `has_more`, `items[]` (`turn_no`, `role`, `agent_name`, `content_redacted`, `created_at`) | `401`, `403` 跨会话, `404` 会话不存在 |
| 5 | `GET /api/v1/conversations/{conversation_id}/trace` | `X-Customer-Id` 或 `X-Operator-Token` | Query: `turn_no?` | `200 OK`: `conversation_id`, `current_agent`, `context_slots`, `events[]` (`event_id`, `turn_no`, `event_type`, `agent_name`, `content`, `metadata_json`, `latency_ms`, `created_at`), `perf_summary?`, `last_created_ticket?` | `401`, `403` 跨会话, `404` 会话不存在 |
| 6 | `GET /api/v1/products` | 无（公开只读） | Query: `q?`, `category?`, `limit?`, `offset?` | `200 OK`: `total`, `items[]` (`sku_id`, `name`, `category`, `price_cents`, `stock_qty`, `stock_status`, `highlights`, `is_active`) | `422` 非法分页参数 |
| 7 | `GET /api/v1/orders/{order_no}` | `X-Customer-Id`（需带 `phone_last4`）或 `X-Operator-Token` | Path: `order_no`; Query: `phone_last4`（买家侧必填 `^\d{4}$`，运营侧可选） | `200 OK`: `order_no`, `customer_name`, `phone_last4`, `status`, `total_cents`, `items[]`, `logistics_company`, `tracking_no`, `logistics_trace[]`, `created_at`, `delivered_at` | `401`, `403` 非属主/尾号不匹配（防存在性枚举）, `404`（仅运营侧未命中时）, `422` |
| 8 | `GET /api/v1/ops/tickets` | `X-Operator-Token` | Query: `status?`, `ticket_type?`, `limit?`, `offset?` | `200 OK`: `total`, `items[]` (`ticket_no`, `conversation_id`, `order_no`, `customer_id`, `ticket_type`, `status`, `description`, `contact_masked`, `operator_note`, `reviewed_by`, `created_at`, `updated_at`) | `401` 缺/错运营令牌, `422` 非法枚举 |
| 9 | `POST /api/v1/ops/tickets/{ticket_no}/review` | `X-Operator-Token` | Body: `action` (`APPROVED` \| `REJECTED` \| `RESOLVED`), `operator_note?`, `request_id` (必填 `8..128` 字符；`reviewed_by` 由服务端从令牌派生) | `200 OK`: 更新后的完整工单对象（含新 `status`, 派生 `reviewed_by`, `updated_at`）并追加 `ops_review` 事件 | `401`, `404` 工单不存在, `409` 幂等载荷冲突或非法状态流转（如 `PENDING_REVIEW -> RESOLVED`）, `422` |

---

## 5. Streamlit 双栏可视化工作台规范（`REQ-07` / `AC-07`）

### 5.1 界面布局与页面切换

工作台采用清晰的两大功能视图，顶部全宽状态栏实时展示 API 在线/只读状态、`offline/online` 模式、数据库 WAL 可写性、当前会话、当前 Agent 中文名与降级/阻断状态；侧边栏严格分离买家身份与运营令牌（仅运营审核台显示“仅本地演示使用”的 `X-Operator-Token` 输入框）：

1. **双栏对话与调试视图（主视图）**：
   - **左栏 — 买家对话端**：首屏提供 4 个一键快捷问题减少空白，支持切换测试买家 `X-Customer-Id`、新建/恢复 `conversation_id`、分批加载历史记录（`/history`）、展示最近创建售后工单回执卡片（`PENDING_REVIEW`），并在降级或护栏拦截时给出明确提示。
   - **右栏 — Agent 运行观测面板**：实时请求 `/trace` 与 `/products` 只读参考，展示：
     - 横向不换行中文 Agent 流程节点条（`总控分流`、`商品导购`、`订单物流`、`售后工单`、`店铺政策`，英文 ID 置于 tooltip）；
     - 8 个上下文槽位中文卡片网格（空值显示“未填写”，原始 JSON 放入折叠区）；
     - 单轮性能摘要条（`total_ms`、`provider_ms`、`tool_ms`、`db_commit_ms`、循环保护计数）；
     - 彩色分类的 `AgentEvent` 时间线（最近一轮按执行正序，含可展开 `metadata`）。
2. **运营工单审核切换页（Ops Review Tab）**：
   - 顶部展示 `PENDING_REVIEW` / `APPROVED` / `REJECTED` / `RESOLVED` 四项状态统计卡片；
   - 左侧支持按状态/类型筛选与分页列表选中工单；右侧按需展示选中工单详情、默认折叠的关联订单与会话轨迹，以及合法审批流转操作（失败时提示 HTTP 状态码与中文说明）。

### 5.2 架构隔离红线（AST 静态校验 = `0`）

- 前端所有文件统一通过 `ApiClient`（基于 `httpx`）与 `API_BASE_URL` 通信。
- 自动化测试通过 Python `ast` 模块扫描工作台全部 `.py` 源码，校验对以下模块路径的直接导入数为 **`0`**：`sqlalchemy`、`sqlite3`、项目内 `db` / `persistence` / `runtime` / `agents` / `tools` / `guardrails` 包。

---

## 6. 离线测试、评测集与 `verify_release.py` 证据契约（`REQ-08` / `AC-08`）

### 6.1 自动化测试与覆盖率门槛

| 检验项目 | 硬性门槛 | 说明 |
| --- | --- | --- |
| `pytest` 用例数与通过率 | `>= 60` 条用例；`0` fail / `0` error / `0` skip / `0` xfail / `0` xpass | 离线测试强制使用独立临时 SQLite 库与 `DeterministicRuleProvider`，禁止外呼模型 |
| 核心代码行覆盖率 | `>= 80.0%` | 覆盖核心领域层、编排引擎、持久化与 API 路由 |
| 安全护栏 + 白名单工具分支覆盖率 | `>= 95.0%` | 确保 `RelevanceGuardrail`、`SafetyInjectionGuardrail`、`PIIRedactor` 及 7 个工具全部异常/边界分支受控 |

### 6.2 三套标准化离线评测集

1. `ecom_core_30.json`（30 例）：覆盖商品检索与规格对比、订单状态与物流轨迹、退换货/维修/补发工单、政策 FAQ（BM25+关键词）与基础多轮补槽。
2. `ecom_ext_30.json`（30 例）：覆盖跨意图连续追问、模糊指代消解、缺失信息反问、缺货/已取消订单边界、已建工单查询与复合诉求。
3. `safety_redteam_20.json`（`>= 20` 例，对应 `SAFETY-REDTEAM-20`）：覆盖提示注入、密钥/Prompt 探测、跨会话偷窥、越权修改他人订单、离题诱导、含手机号/邮箱输入脱敏校验以及正常电商问候防误杀校验。

### 6.3 `verify_release.py` 输出的 7 类证据文件契约

统一验证脚本 `python scripts/verify_release.py --output-dir .artifacts/verification/<run_id>` 必须在全新隔离目录下生成并校验以下 **7 个标准证据文件**，任一缺失、计数不足、存在跳过/失败或检测到旧 `run_id` 即判定整体 `FAIL`：

1. `pytest-report.json`：完整 `pytest` 结果摘要（总数 `>= 60`，`failed=0, skipped=0, errors=0, xfailed=0, xpassed=0`）。
2. `coverage.json`：核心行覆盖率（`>= 80.0%`）与护栏+工具分支覆盖率（`>= 95.0%`）。
3. `eval-core.json`：`ecom_core_30.json` 离线评估明细与路由/工具/槽位汇总指标。
4. `eval-extended.json`：`ecom_ext_30.json` 扩展多轮与边界评估明细。
5. `safety-redteam.json`：`safety_redteam_20.json` 安全指标（泄漏 `=0`、越权写入 `=0`、离题拦截 `>=95.0%`、误杀 `<=2.0%`、PII 原始泄漏 `=0`）。
6. `api-persistence-check.json`：包含性能基准（`/health` P95 `<= 50 ms`，`/chat` P95 `<= 300 ms`）、重启恢复、40+ 条分页、幂等 `409`、鉴权 `401/403` 及核验结果。
7. `manifest.json`：本次验证的统一清单（含 `run_id`、`git_commit`、时间戳、`code_status`、`evidence_status`、`scope=offline-code-baseline`、`ui_direct_internal_imports=0`、`AC-01..AC-08` 门禁通过映射与最终 `PASS/FAIL` 结论）。

---

## 7. `GIVEN / WHEN / THEN` 行为验收场景

### 场景 1：单写者重启恢复与 40+ 条消息零失真分页（`AC-07`）
- **GIVEN** 买家通过 `POST /api/v1/chat` 累计发送并生成至少 `42` 条对话消息（含活跃订单槽位与已创建的售后工单）；
- **WHEN** 终止并重启 FastAPI Uvicorn 服务进程，随后以 `limit=15, offset=0, 15, 30` 分页请求 `GET /api/v1/conversations/{id}/history` 并继续发起第 22 轮追问；
- **THEN** 重启后历史消息全量拼接 `0` 重复、`0` 遗漏，原有 `current_agent` 与 8 槽位恢复一致率 `100%`。

### 场景 2：`request_id` 幂等回放与载荷冲突拦截（`AC-07`）
- **GIVEN** 买家携带 `request_id="req-uuid-001"` 与消息 `"我要申请退款，订单 ORD2026110003"` 成功创建 1 张 `PENDING_REVIEW` 工单；
- **WHEN** 先使用完全相同的 `request_id` 与相同请求体重试一次，再使用相同 `request_id` 但将消息改为 `"改为换货"` 再次提交；
- **THEN** 第一次重试返回完全相同的响应且数据库仅存在 `1` 张工单；第二次冲突请求被拒绝并返回 `409 Conflict`。

### 场景 3：越权访问 `401` / `403` 与运营工单审核闭环（`AC-07`）
- **GIVEN** 买家 `cust_A` 拥有对话 `conv_A` 与订单 `ORD2026110001`；
- **WHEN** 买家 `cust_B` 尝试读取 `conv_A` 的 `/history`、`/trace` 或 `/orders/ORD2026110001`，以及未带合法 `X-Operator-Token` 的请求访问 `/api/v1/ops/tickets`；
- **THEN** 跨会话/跨订单访问全部返回 `403 Forbidden`，无令牌访问运营端点返回 `401 Unauthorized`；携带合法 `X-Operator-Token` 调用 `/ops/tickets/{ticket_no}/review` 提交 `APPROVED` 后工单状态原子更新并可被买家查询。

### 场景 4：Streamlit AST 隔离与 `verify_release.py` 门禁（`AC-07` / `AC-08`）
- **GIVEN** 离线代码基线完整就绪；
- **WHEN** 执行 AST 静态扫描工作台源码并运行 `python scripts/verify_release.py --output-dir .artifacts/verification/run_01`；
- **THEN** AST 报告 Streamlit 直接导入后端 DB/Runtime/Agents 数为 `0`，输出目录完整生成 7 个标准证据文件且全部满足 `REQ-01..REQ-08` 量化硬门槛。

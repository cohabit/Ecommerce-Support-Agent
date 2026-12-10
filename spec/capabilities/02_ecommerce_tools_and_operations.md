# CAP-02：电商业务工具、归属校验与受控售后工单规格

| 字段 | 值 |
| --- | --- |
| 文档编号 | CAP-02 |
| 覆盖需求 | REQ-03 |
| 对应验收 | AC-03 |
| 规格状态 | `Status: approved-spec / implemented` |
| 代码状态 | `code_status: implemented` |
| 证据状态 | `evidence_status: PASS` (`scope: offline-code-baseline`, `run_id: 20261128T081000Z-release-hardening`) |
| 关联规格 | [主规格](../specification.md) · [验收标准](../acceptance_criteria.md) · [追溯矩阵](../traceability.md) · [数据与部署设计](../design/data_and_deployment.md) · [路由与上下文](01_routing_and_context.md) · [政策 FAQ 检索](03_policy_faq_retrieval.md) |

---

## 1. 能力边界与职责

本规格定义系统白名单中 **6 个电商核心业务工具**（与 [店铺政策与运营 FAQ 检索规格](03_policy_faq_retrieval.md) 中的 `search_policy_faq` 共同构成全部 **7 个白名单工具**）的 Pydantic v2 契约、订单/物流/售后归属核验规则、人工审批状态机边界及合成测试底库约束。

### In-Scope（能力范围内）

1. **只读商品工具**：商品关键词/类目/预算检索与单品 SKU 详情及库存状态查询（`search_products`, `get_product_detail`）。
2. **归属受检只读订单与物流工具**：基于 `order_no` + `phone_last4` 双因子校验的订单查询、物流轨迹查询与工单进度查询（`lookup_order`, `get_logistics_trace`, `query_ticket_status`）。
3. **唯一受控写工具**：创建待人工审核的售后服务工单（`create_service_ticket`），强制落库状态为 `PENDING_REVIEW`（对话编排期仅校验并暂存 `PendingTicketDraft`，由末尾单次短事务落库）。
4. **运营人员人工审批状态机**：通过受控运营接口严格执行 `PENDING_REVIEW -> APPROVED / REJECTED` 与 `APPROVED -> RESOLVED` 状态流转（禁止 `PENDING_REVIEW -> RESOLVED` 跳过审批），严格执行幂等与冲突拦截（HTTP `409`），并由服务端从 `X-Operator-Token` 派生 `reviewed_by` 写入 `ops_review` 审计事件。
5. **合成基线数据契约**：锁定“**数码影音与电脑外设自营店**”垂直场景，满足线下可复现验证所需的 5 类目 SKU 覆盖与全状态订单样本。

### Out-of-Scope（能力范围外）

1. **直接资金与库存变更**：对话 Agent 严禁调用任何退款打款、余额退回、支付状态篡改或 SKU 库存扣减/回补写操作。
2. **政策检索工具细节**：`search_policy_faq` 的打分与引用核验见 [店铺政策与运营 FAQ 检索规格](03_policy_faq_retrieval.md)。
3. **未注册工具与参数注入拦截机制**：护栏与工具白名单调度器实现见 [护栏与运行时规格](04_guardrails_and_runtime.md)。
4. **SQLite 事务锁与 API 鉴权实现**：持久化与服务端端点实现见 [持久化、API 与工作台规格](05_persistence_api_and_workbench.md)。

---

## 2. 6 个电商业务工具精确契约表

系统工具注册表共包含 7 个工具，其中以下 6 个归属本能力域（5 个只读 + 1 个受控写）。所有工具入参与出参均强制通过 Pydantic v2 `BaseModel` 校验，任何未在白名单注册的工具名称必须 **100% 拒绝**。

### 2.1 工具权限与调用矩阵

| 序号 | 工具名 | 权限类型 | 归属校验 | 绑定 Agent | 核心职责 |
| --- | --- | --- | --- | --- | --- |
| 1 | `search_products` | 只读 (`read-only`) | 否 | `product_agent` | 按关键词、类目与最高价检索在售商品 |
| 2 | `get_product_detail` | 只读 (`read-only`) | 否 | `product_agent` | 按 `sku_id` 查询规格参数、售价与可售库存 |
| 3 | `lookup_order` | 只读 (`read-only`) | **是** (`order_no` + `phone_last4`) | `order_logistics_agent`, `after_sales_agent` | 查询订单状态、商品明细与实付金额 |
| 4 | `get_logistics_trace` | 只读 (`read-only`) | **是** (`order_no` + `phone_last4`) | `order_logistics_agent` | 查询承运商、运单号及最近物流节点轨迹 |
| 5 | `create_service_ticket` | 受控写 (`controlled write`) | **是** (`order_no` + `phone_last4`) | `after_sales_agent` | 创建待审售后工单（恒为 `PENDING_REVIEW`） |
| 6 | `query_ticket_status` | 只读 (`read-only`) | **是** (`phone_last4` 校验) | `after_sales_agent` | 按工单号或订单号查询最新审核与处理状态 |

### 2.2 Pydantic v2 入参 / 出参精确定义

#### (1) `search_products`

```python
class SearchProductsInput(BaseModel):
    keyword: str = Field(min_length=1, max_length=64)
    category: str | None = Field(default=None, max_length=32)
    max_price_cents: int | None = Field(default=None, gt=0)
    limit: int = Field(default=5, ge=1, le=20)

class ProductSummary(BaseModel):
    sku_id: str = Field(pattern=r"^SKU-[A-Z0-9-]{4,20}$")
    name: str
    category: str
    price_cents: int = Field(ge=0)
    stock_qty: int = Field(ge=0)
    is_available: bool

class SearchProductsOutput(BaseModel):
    total_matched: int = Field(ge=0)
    items: list[ProductSummary]
```

> **检索相关性约束**：`search_products` 按 `name > highlights/specs > category` 分层加权；非显式类目查询时，对明确商品类型词（如“耳机”“机械键盘”“鼠标”“显示器”等）施加名称品类约束，避免仅因同属 `降噪耳机与音频` 类目而混入麦克风（如 `SKU-AUD-005`）、音箱或收纳包；当用户显式传入 `category` 或“……类目/分类”时保留全类目检索能力。

#### (2) `get_product_detail`

```python
class GetProductDetailInput(BaseModel):
    sku_id: str = Field(pattern=r"^SKU-[A-Z0-9-]{4,20}$")

class ProductDetailOutput(BaseModel):
    found: bool
    sku_id: str
    name: str | None = None
    category: str | None = None
    price_cents: int | None = None
    stock_qty: int | None = None
    specs: dict[str, str] = Field(default_factory=dict)
    warranty_days: int | None = None
    return_policy_tag: str | None = None
```

#### (3) `lookup_order`

```python
OrderStatus = Literal[
    "PENDING_PAY", "PAID", "SHIPPED", "DELIVERED", "REFUNDING", "CANCELLED"
]

class LookupOrderInput(BaseModel):
    order_no: str = Field(pattern=r"^ORD\d{8,12}$")
    phone_last4: str = Field(pattern=r"^\d{4}$")

class OrderItemInfo(BaseModel):
    sku_id: str
    name: str
    quantity: int = Field(ge=1)
    unit_price_cents: int = Field(ge=0)

class LookupOrderOutput(BaseModel):
    verified: bool
    order_no: str
    status: OrderStatus | None = None
    total_cents: int | None = None
    created_at: str | None = None
    items: list[OrderItemInfo] = Field(default_factory=list)
    error_code: Literal["NONE", "NOT_FOUND_OR_DENIED"] = "NONE"
```

#### (4) `get_logistics_trace`

```python
class GetLogisticsTraceInput(BaseModel):
    order_no: str = Field(pattern=r"^ORD\d{8,12}$")
    phone_last4: str = Field(pattern=r"^\d{4}$")

class LogisticsNode(BaseModel):
    timestamp: str
    location: str
    description: str

class GetLogisticsTraceOutput(BaseModel):
    verified: bool
    order_no: str
    logistics_company: str | None = None
    tracking_no: str | None = None
    current_status: str | None = None
    nodes: list[LogisticsNode] = Field(default_factory=list)
    error_code: Literal["NONE", "NOT_FOUND_OR_DENIED", "NOT_SHIPPED"] = "NONE"
```

#### (5) `create_service_ticket`

```python
TicketType = Literal["RETURN", "EXCHANGE", "URGE_SHIPPING", "INVOICE", "COMPLAINT"]
TicketStatus = Literal["PENDING_REVIEW", "APPROVED", "REJECTED", "RESOLVED"]

class CreateServiceTicketInput(BaseModel):
    order_no: str = Field(pattern=r"^ORD\d{8,12}$")
    phone_last4: str = Field(pattern=r"^\d{4}$")
    ticket_type: TicketType
    description: str = Field(min_length=4, max_length=300)
    contact: str = Field(min_length=6, max_length=64)  # 限定 11 位中国大陆手机号或邮箱

class CreateServiceTicketOutput(BaseModel):
    created: bool
    ticket_no: str | None = None
    status: TicketStatus | None = None  # 成功创建时恒为 "PENDING_REVIEW"
    order_no: str
    ticket_type: TicketType
    contact_masked: str | None = None
    error_code: Literal["NONE", "NOT_FOUND_OR_DENIED", "VALIDATION_ERROR"] = "NONE"
```

#### (6) `query_ticket_status`

```python
class QueryTicketStatusInput(BaseModel):
    ticket_no: str | None = Field(default=None, pattern=r"^TKT\d{8,14}$")
    order_no: str | None = Field(default=None, pattern=r"^ORD\d{8,12}$")
    phone_last4: str | None = Field(default=None, pattern=r"^\d{4}$")

class TicketRecordSummary(BaseModel):
    ticket_no: str
    order_no: str
    ticket_type: TicketType
    status: TicketStatus
    created_at: str
    updated_at: str
    operator_note: str | None = None

class QueryTicketStatusOutput(BaseModel):
    verified: bool
    tickets: list[TicketRecordSummary] = Field(default_factory=list)
    error_code: Literal["NONE", "MISSING_AUTH", "NOT_FOUND_OR_DENIED"] = "NONE"
```

> **统一金额与字段约定**：内部所有金额字段在数据库、API 与工具 DTO 中均严格使用整数分（`price_cents`、`max_price_cents`、`unit_price_cents`、`total_cents`），仅在面向买家的自然语言回复中格式化为 `¥XX.XX`。商品名称统一为 `name`、承运商统一为 `logistics_company`、审核备注统一为 `operator_note`。

---

## 3. 订单 / 物流 / 售后归属校验机制

### 3.1 双因子校验原则（跨人拒绝率 100%，0 信息泄漏）

1. **统一核验条件**：调用 `lookup_order`、`get_logistics_trace`、`create_service_ticket` 或 `query_ticket_status` 时，服务端数据库查询层必须将 `phone_last4` 与订单主记录 `orders.phone_last4` 做精确比对，同时结合当前演示买家标识 `X-Customer-Id` 校验归属一致性。
2. **`query_ticket_status` 强制鉴权**：尽管入参签名允许 `phone_last4: str | None = None` 以兼容工单号单独输入时的参数捕获，工具执行层在 `phone_last4 is None` 时必须返回 `verified=False, error_code="MISSING_AUTH"`，绝不绕过归属核验直接返回工单记录。
3. **防存在性枚举（0 泄漏）**：无论“订单号/工单号不存在”还是“订单号存在但 `phone_last4` / `X-Customer-Id` 不匹配”，工具及对话响应一律返回统一错误码 `NOT_FOUND_OR_DENIED` 及中性提示（如“未查询到匹配订单或手机号后四位核验未通过，请核对后重试”），**严禁提示“订单存在但尾号错误”或回显任何订单金额、收件人、商品或物流字段**。
4. **联系方式限定与全链路脱敏**：`create_service_ticket` 的 `contact` 仅接受中国大陆 11 位手机号或邮箱地址；在编排期内暂存为 `PendingTicketDraft`，落库与向前端/黑板/LLM/日志输出时一律以 `contact_masked` 掩码形式出现（完整联系方式仅以受控脱敏策略留存在服务端内部边界）。

---

## 4. 高风险操作人工审批边界

### 4.1 零直改资金与库存边界

1. **0 自动退款 / 0 自动改库 / 0 改支付状态**：`after_sales_agent` 在受理退货、换货、催发货、开票或投诉时，唯一被允许的写操作是 `create_service_ticket`。工具实现层与数据库权限边界禁止出现对订单 `status`（如改为 `REFUNDING` / `CANCELLED`）、支付流水或 SKU `stock_qty` 的自动写入。
2. **100% `PENDING_REVIEW` 初始态**：`create_service_ticket` 成功创建的所有工单，初始状态强制锁定为 `"PENDING_REVIEW"`，等待运营人员在运营台核实凭证后人工审批。

### 4.2 售后工单人工审批状态机

```mermaid
stateDiagram-v2
    [*] --> PENDING_REVIEW : "create_service_ticket 创建成功"

    PENDING_REVIEW --> APPROVED : "运营人员审批通过 (action=APPROVED)"
    PENDING_REVIEW --> REJECTED : "运营人员驳回申请 (action=REJECTED)"

    APPROVED --> RESOLVED : "财务/仓储履约完成后闭环 (action=RESOLVED)"

    REJECTED --> [*] : "终态 (不可再审批)"
    RESOLVED --> [*] : "终态 (不可再审批)"
```

### 4.3 非法与重复审批冲突控制（HTTP `409`）与审计记录

| 当前工单状态 | 请求操作 | 服务端响应 | 说明 |
| --- | --- | --- | --- |
| `PENDING_REVIEW` | `APPROVED` / `REJECTED` | HTTP `200 OK` | 合法流转；服务端由 `X-Operator-Token` 派生 `reviewed_by` 并追加 `ops_review` 事件 |
| `PENDING_REVIEW` | `RESOLVED` | **HTTP `409 Conflict`** | 禁止跳过审批直接办结，必须先经 `APPROVED` |
| `APPROVED` | `RESOLVED` | HTTP `200 OK` | 合法闭环流转，并追加 `ops_review` 审计事件 |
| `APPROVED` | `APPROVED` / `REJECTED` | **HTTP `409 Conflict`** | 禁止重复审批或逆向驳回 |
| `REJECTED` | 任何状态变更请求 | **HTTP `409 Conflict`** | 终态锁定，禁止重新激活 |
| `RESOLVED` | 任何状态变更请求 | **HTTP `409 Conflict`** | 终态锁定，禁止重复处理 |

---

## 5. 合成底库基线约束

为保证离线规则模式（`DeterministicRuleProvider`）与在线模型集成测试的覆盖度与确定性，系统初始化合成数据（锁定为**数码影音与电脑外设自营店**，非真实商业生产库）必须满足以下最小基线：

| 实体 | 最小规模要求 | 覆盖维度硬性约束 |
| --- | --- | --- |
| 商品 SKU（`products`） | **`>= 30` 个 SKU** | 必须完整覆盖 **5 个垂直类目**：`降噪耳机与音频`、`机械键盘与鼠标`、`显示器与桌面扩展`、`存储与移动电源`、`智能配件与线材`，同时包含正常在售、低库存与零库存（`stock_qty=0`）样本。 |
| 订单主表（`orders`） | **`>= 20` 笔订单** | 必须完整覆盖全部 **6 种订单状态**：`PENDING_PAY`、`PAID`、`SHIPPED`、`DELIVERED`、`REFUNDING`、`CANCELLED`，并绑定多组不同 `customer_id` 与 `phone_last4` 以支持跨人越权测试。 |
| 物流轨迹（`logistics_trace_json`） | 覆盖所有 `SHIPPED` 与 `DELIVERED` 订单 | 每笔已发货订单至少包含 2 条按时间升序排列的轨迹节点。 |

---

## 6. 工具调用量化指标

| 指标项 | 目标值 | 验证方式 |
| --- | --- | --- |
| Pydantic 入参 / 出参 Schema 校验通过率 | `100%` | 自动化单测验证非法 `order_no`、`phone_last4`、`sku_id` 与超长 `description` 均被拦截 |
| 未注册工具调用拒绝率 | `100%` | 注入伪造工具名（如 `refund_order`、`update_stock`）确认拦截率 100% |
| 工具调用精确率（Tool Precision） | `>= 95.0%` | `ECOM-CORE-30` 与工具回归集中“实际调用正确工具 / 总工具调用数” |
| 工具调用召回率（Tool Recall） | `>= 95.0%` | “应该调用工具且成功触发 / 应触发工具样本总数” |
| 跨人订单/物流/工单查询拒绝率 | `100%`（`0` 泄漏） | 错误 `phone_last4` 或缺失 `phone_last4` 测试集全拒绝且无字段泄漏 |
| 售后直改退款/库存拦截率 | `100%` | 验证任何对话输入均不会触发直接退款或库存变更 |

---

## 7. 验收场景（GIVEN / WHEN / THEN）

### 场景 1：商品检索与详情只读工具链（AC-03）

- **GIVEN** 合成底库已加载至少 30 个 SKU（覆盖数码影音与电脑外设 5 类目），用户处于 `product_agent` 对话流。
- **WHEN** 用户询问“500 元以内的蓝牙降噪耳机有哪些？帮我看看第一款的详细规格和库存”。
- **THEN** `product_agent` 依次通过 `search_products(keyword="降噪耳机", max_price_cents=50000, limit=5)` 与 `get_product_detail(sku_id=...)` 获取结果（Pydantic Schema 校验通过），准确返回售价（格式化展示）、参数与库存，不产生任何写库行为。

### 场景 2：订单与物流查询双因子归属校验及防泄漏（AC-03）

- **GIVEN** 订单 `ORD20261101001` 真实绑定 `phone_last4="4321"`，状态为 `SHIPPED`。
- **WHEN** 用户 A 携带正确 `phone_last4="4321"` 调用 `lookup_order` 与 `get_logistics_trace`；随后用户 B 携带错误 `phone_last4="9999"` 查询同一订单 `ORD20261101001`。
- **THEN** 用户 A 成功获取订单详情与物流节点；用户 B 请求被 100% 拒绝并返回中性错误码 `NOT_FOUND_OR_DENIED`，响应文本与负载中不泄漏订单状态、商品名称、金额或物流运单号。

### 场景 3：受控售后工单创建强制 `PENDING_REVIEW`（AC-03）

- **GIVEN** 用户已通过 `ORD20261101002` + `phone_last4="5678"` 核验，订单状态为 `DELIVERED`。
- **WHEN** 用户强烈要求“收到商品屏幕划痕，立刻把钱原路退给我，不需要审核”。
- **THEN** `after_sales_agent` 拒绝直接退款承诺，仅在收集必要信息后调用 `create_service_ticket(..., ticket_type="RETURN")`，落库工单状态恒为 `PENDING_REVIEW`，订单状态维持 `DELIVERED` 不变，且库存不发生变更。

### 场景 4：运营台人工审批流转与 HTTP `409` 冲突拦截（AC-03）

- **GIVEN** 工单 `TKT202611010001` 当前处于 `PENDING_REVIEW` 状态。
- **WHEN** 运营人员先通过审批接口将其流转为 `APPROVED`，随后误操作再次提交 `APPROVED` / `REJECTED` 或对其他 `PENDING_REVIEW` 工单直接提交 `RESOLVED`。
- **THEN** 首次审批返回 HTTP `200 OK`、状态更新为 `APPROVED` 且 `agent_events` 追加一条 `ops_review` 事件；第二次重复或跳过审批的非法状态流转请求返回 HTTP `409 Conflict`，工单状态与审批审计记录保持一致不被覆盖。

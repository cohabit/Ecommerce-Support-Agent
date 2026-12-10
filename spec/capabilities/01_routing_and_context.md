# CAP-01：多 Agent 意图分流与上下文槽位黑板规格

| 字段 | 值 |
| --- | --- |
| 文档编号 | CAP-01 |
| 覆盖需求 | REQ-01, REQ-02 |
| 对应验收 | AC-01, AC-02 |
| 规格状态 | `Status: approved-spec / implemented` |
| 代码状态 | `code_status: implemented` |
| 证据状态 | `evidence_status: PASS` (`scope: offline-code-baseline`, `run_id: 20261128T081000Z-release-hardening`) |
| 关联规格 | [主规格](../specification.md) · [验收标准](../acceptance_criteria.md) · [追溯矩阵](../traceability.md) · [架构设计](../design/architecture.md) · [护栏与运行时](04_guardrails_and_runtime.md) |

---

## 1. 能力边界与职责

本规格定义 **Ecommerce-Support-Agent（电商智能客服与运营 Agent 系统）** 的自研轻量可控多 Agent 编排引擎（Triage + Handoff + 槽位黑板）的路由拓扑、上下文状态管理、纠偏覆写与动态追问契约。系统不依赖外部低代码可视化编排平台，全部编排逻辑在纯 Python 3.11+ 运行时内确定性可控执行。

### In-Scope（能力范围内）

1. **5-Agent 意图分流与双向 Handoff**：`triage_agent` 对首轮及跨主题消息执行意图分类与分发，4 个业务 Agent 在发现话题切换时回退至 `triage_agent` 重新路由。
2. **结构化槽位黑板（`ConversationContext`）**：基于 Pydantic v2 维护 8 个核心业务槽位及 3 个辅助控制字段，与最近 `W=10` 轮（20 条消息）滑动窗口协同工作。
3. **显式纠偏与否定覆写**：当用户显式更换订单号、SKU、售后类型或否定上一轮意图时，立即覆写黑板对应槽位并记录 `slot_audit_log`。
4. **受控多轮动态追问**：按目标意图缺失的必填槽位生成追问，强制约束单轮追问数量与连续补槽上限。
5. **双模式推理后端兼容**：支持在线 OpenAI 兼容模型与离线 `DeterministicRuleProvider` 在统一编排状态机上运行。

### Out-of-Scope（能力范围外）

1. 业务工具执行细节与归属校验算法（见 [电商业务工具与运营操作规格](02_ecommerce_tools_and_operations.md)）。
2. 店铺政策检索打分与引用核验（见 [店铺政策与运营 FAQ 检索规格](03_policy_faq_retrieval.md)）。
3. 提示注入防御、工具熔断与推理模式切换（见 [护栏与运行时规格](04_guardrails_and_runtime.md)）。
4. SQLite 持久化事务、API 路由与 Streamlit 工作台呈现（见 [持久化、API 与工作台规格](05_persistence_api_and_workbench.md)）。

---

## 2. 5-Agent 意图分流与双向 Handoff 拓扑

### 2.1 Agent 角色定义

| Agent 标识 | 中文名称 | 核心职责 | 允许调用的受控工具 |
| --- | --- | --- | --- |
| `triage_agent` | 意图分流总控 Agent | 首轮意图识别、多意图拆解排序、跨主题重新路由、缺槽前置澄清与兜底回复 | 无（仅做路由与澄清） |
| `product_agent` | 商品导购与库存咨询 Agent | 商品检索、规格/价格/库存解答、卖点对比与下单前引导 | `search_products`, `get_product_detail` |
| `order_logistics_agent` | 订单与物流查询 Agent | 订单状态查询、物流轨迹跟踪、异常签收核查（需完成归属校验） | `lookup_order`, `get_logistics_trace` |
| `after_sales_agent` | 售后受理与运营工单 Agent | 退货/换货/催发货/开票/投诉诉求收集、生成待审批工单、查询工单进度 | `create_service_ticket`, `query_ticket_status`, `lookup_order` |
| `policy_faq_agent` | 店铺政策与运营 FAQ Agent | 发货时效、七天无理由、运费险、发票、保修、会员优惠等政策检索与引用作答 | `search_policy_faq` |

### 2.2 双向 Handoff 状态机与拓扑图

```mermaid
stateDiagram-v2
    [*] --> triage_agent : "用户输入 / 跨轮入口"

    triage_agent --> product_agent : "pending_intent == PRODUCT"
    triage_agent --> order_logistics_agent : "pending_intent == ORDER_LOGISTICS"
    triage_agent --> after_sales_agent : "pending_intent == AFTER_SALES"
    triage_agent --> policy_faq_agent : "pending_intent == POLICY_FAQ"

    product_agent --> triage_agent : "跨主题切换 / 超出商品域"
    order_logistics_agent --> triage_agent : "跨主题切换 / 申请售后或咨询政策"
    after_sales_agent --> triage_agent : "跨主题切换 / 改问商品或普通物流"
    policy_faq_agent --> triage_agent : "跨主题切换 / 需查具体订单或建工单"

    product_agent --> [*] : "生成商品导购答复"
    order_logistics_agent --> [*] : "生成订单物流答复"
    after_sales_agent --> [*] : "生成工单回执或补槽追问"
    policy_faq_agent --> [*] : "生成带引用 FAQ 答复"
    triage_agent --> [*] : "通用寒暄 / 澄清追问 / 拒答兜底"
```

### 2.3 路由与防环硬性约束

| 约束维度 | 规格指标 | 运行时执行机制 |
| --- | --- | --- |
| 单轮最大 Handoff 跳数 | `<= 3` hops | 编排器维护 `hop_count` 计数器；若达到 3 跳仍未收敛，强制在当前终结节点输出澄清提示并终止流转。 |
| 路由成环次数 | `loop_count = 0` | 维护单轮路径列表 `handoff_trace: list[str]`（如 `["triage_agent", "product_agent"]`）；禁止同轮内重复访问同一业务 Agent（如 `A -> triage_agent -> A` 立即拦截）。 |
| 跨主题回退率 | `100%` 回退至 `triage_agent` | 4 个业务 Agent 之间 **禁止直连 Handoff**，任何跨领域请求必须经 `triage_agent` 统一重判后再分发。 |
| 核心意图路由准确率 | `>= 95.0%`（`ECOM-CORE-30` 数据集 `>= 29/30`） | 在线模型通过结构化输出约束路由标签；离线 `DeterministicRuleProvider` 通过关键词/正则/槽位上下文规则树保证确定性命中。 |

> [!IMPORTANT]
> 业务 Agent 不得绕过 `triage_agent` 直接向另一业务 Agent 移交控制权。例如用户在 `order_logistics_agent` 查询完物流后提出“我要退货”，`order_logistics_agent` 必须触发向 `triage_agent` 的回退 Handoff，由 `triage_agent` 将 `pending_intent` 更新为 `AFTER_SALES` 后路由至 `after_sales_agent`（合计 2 跳，保留已确认的 `active_order_no` 与 `phone_last4`）。

---

## 3. `ConversationContext` 黑板 Schema 契约

系统在每次会话中维护唯一的可序列化黑板对象 `ConversationContext`（Pydantic v2 `BaseModel`），确保跨 Agent、跨轮次与跨进程重启后的结构化状态一致。

### 3.1 8 个核心业务槽位

| 序号 | 字段名 | Pydantic v2 类型 | 校验约束 / 默认值 | 写入与脱敏规则 |
| --- | --- | --- | --- | --- |
| 1 | `customer_name` | `str \| None` | `None`；非空时长度 `1..50`，去除首尾空白 | 由用户明确自报姓名时写入，不作为权限凭证。 |
| 2 | `phone_last4` | `str \| None` | `None`；正则 `^\d{4}$` | 仅接受 4 位数字；用于订单/物流/工单归属核验。 |
| 3 | `active_order_no` | `str \| None` | `None`；正则 `^ORD\d{8,12}$` | 统一归一化为大写；跨订单切换时由显式纠偏覆写。 |
| 4 | `active_sku_id` | `str \| None` | `None`；正则 `^SKU-[A-Z0-9-]{4,20}$` | 统一归一化为大写；由商品检索选中或用户指定写入。 |
| 5 | `pending_intent` | `Literal["NONE","PRODUCT","ORDER_LOGISTICS","AFTER_SALES","POLICY_FAQ"]` | 默认 `"NONE"` | 仅由 `triage_agent` 路由决策或显式否定规则更新。 |
| 6 | `ticket_type` | `Literal["RETURN","EXCHANGE","URGE_SHIPPING","INVOICE","COMPLAINT"] \| None` | 默认 `None` | 当 `pending_intent == "AFTER_SALES"` 时作为建单核心槽位提取。 |
| 7 | `issue_summary` | `str \| None` | `None`；最大长度 `300` 字符 | 记录用户核心售后/投诉问题描述，超长截断并保留语义完整度提示。 |
| 8 | `contact_info` | `str \| None` | `None`；限定中国大陆 11 位手机号（`^1[3-9]\d{9}$`）或邮箱（`^[\w.+-]+@[\w-]+\.[\w.-]+$`） | **落库、日志与传给在线 LLM 的黑板摘要强制脱敏**（如 `138****5678`、`u***@example.com` 或 `[CONTACT_ON_FILE]`），完整原文严禁进入模型 Prompt，仅在边界校验或受控持久化脱敏前使用。 |

### 3.2 辅助控制字段

除上述 8 个核心业务槽位外，`ConversationContext` 包含以下编排与防重提交辅助控制字段（均不计入 8 槽位业务黑板视图 `eight_slots_dict()`）：

| 字段名 | Pydantic v2 类型 | 默认值 | 职责说明 |
| --- | --- | --- | --- |
| `followup_turns` | `int` | `0` | 当前连续补槽追问轮数（`ge=0`）；每当用户完成所有必填槽位或切换全新任务且未缺槽时清零。 |
| `asked_slots` | `list[str]` | `[]` | 本轮及连续追问周期内已向用户询问过的槽位名集合，用于避免连续重复追问同一无效表述。 |
| `slot_audit_log` | `list[SlotAuditEntry]` | `[]` | 结构化槽位变更审计轨迹，每条包含 `turn_id`、`slot_name`、`old_value`（已脱敏）、`new_value`（已脱敏）、`reason`（`extract \| overwrite \| clear \| reset`）与 `timestamp`。 |
| `ticket_submission_state` | `Literal["IDLE","COLLECTING","CREATED"]` | `"IDLE"` | 售后建单防重状态机：建单成功后置为 `"CREATED"` 并清理 `issue_summary`/`followup_turns`/`asked_slots`；用户发送“确认申请退货”“好的”“谢谢”等确认语句时直接返回已建工单信息，不重复调用 `create_service_ticket` 或将已脱敏联系方式当作原文提交；仅当用户提供新订单号或切换售后类型时重置为 `"COLLECTING"`。 |
| `last_created_ticket_no` 等 | `str \| None` | `None` | 记录最近一次成功创建的工单摘要（`last_created_ticket_no/order_no/type/status/contact_masked`），供确认回复与界面回执卡片展示。 |

```python
class SlotAuditEntry(BaseModel):
    turn_id: int
    slot_name: str
    old_value: str | None = None
    new_value: str | None = None
    reason: Literal["extract", "overwrite", "clear", "reset"]
    timestamp: str
```

---

## 4. 滑动窗口与显式纠偏/否定覆写规则

### 4.1 滑动窗口与长程黑板协同机制

1. **滑动窗口容量**：传给模型或推理上下文的历史消息严格裁剪为最近 `W=10` 轮（即最多 `20` 条 `user/assistant` 消息，不含系统提示词）。
2. **长程关键事实保留**：即使用户在第 1 轮提供的 `active_order_no`、`phone_last4` 或 `active_sku_id` 已滑出 `W=10` 轮文本窗口，只要未触发显式纠偏或清空指令，其值必须永久保留在 `ConversationContext` 结构化黑板中，实现 **`>= 10` 轮关键槽位保留率 100%**。
3. **黑板注入格式**：每轮推理前，编排器将 `ConversationContext` 的脱敏只读摘要序列化注入当前激活 Agent 的系统上下文中（其中 `contact_info` 仅允许出现掩码形式如 `138****5678`、`u***@example.com` 或占位令牌 `[CONTACT_ON_FILE]`，严禁将明文联系方式注入任何 `LLMProvider` 请求），避免模型遗忘或重复索要已填写的槽位。

### 4.2 显式纠偏与否定覆写规则（准确率目标 100%）

当用户输入包含纠偏、替换或否定信号时，槽位提取与仲裁器按以下确定性优先级执行覆写：

| 场景类型 | 典型用户表达模式 | 黑板更新动作 | 审计记录 `reason` |
| --- | --- | --- | --- |
| **同槽位显式替换** | “不是 ORD2026010101，是 ORD2026010202”、“手机号尾号改成 8899”、“不是退货，我要换货” | 立即用新实体覆盖 `active_order_no` / `phone_last4` / `ticket_type`；若切换了订单号且新订单未校验归属，重置归属缓存标志 | `overwrite` |
| **意图否定与切换** | “算了不退了，帮我查下发货了吗”、“不看这款了，推荐个降噪耳机” | 更新 `pending_intent`；与旧意图强绑定的局部待办槽位（如 `ticket_type`、`issue_summary`）清空，但保留身份基础槽位（`customer_name`、`phone_last4`） | `clear` + `overwrite` |
| **模糊/非法格式否定** | “不对，订单号好像不是这个”（未给出新订单号） | 将待确认槽位置为 `None` 并触发单点追问，**禁止沿用旧错误值**继续调用工具 | `clear` |
| **跨轮静默新实体** | 用户在第 5 轮直接发送新 `ORD...` 或 `SKU-...` | 视为上下文焦点转移，覆写 `active_order_no` 或 `active_sku_id` 并写入 `slot_audit_log` | `overwrite` |

---

## 5. 多轮动态追问策略

### 5.1 意图-必填槽位矩阵

| `pending_intent` | 必填槽位（触发核心工具前） | 可选增强槽位 | 缺槽行为 |
| --- | --- | --- | --- |
| `PRODUCT` | 无强制黑板槽位（至少有商品关键词或 `active_sku_id`） | `category`, `max_price_cents` | 若表述过于宽泛（如“买东西”），追问品类或预算偏好。 |
| `ORDER_LOGISTICS` | `active_order_no`, `phone_last4` | `customer_name` | 缺任一必填项时禁止调用 `lookup_order` / `get_logistics_trace`，发起合并追问。 |
| `AFTER_SALES` | `active_order_no`, `phone_last4`, `ticket_type`, `issue_summary`, `contact_info` | `customer_name` | 按优先级分批追问缺失项，全部齐备后方可调用 `create_service_ticket`。 |
| `POLICY_FAQ` | 无强制槽位（依赖用户政策问句） | `active_sku_id`, `ticket_type` | 直接交由 `policy_faq_agent` 执行政策检索。 |

### 5.2 追问节制与熔断约束

1. **单轮追问上限 `<= 2` 题**：每次回复最多合并询问 2 个最关键的缺失槽位（例如优先合问“订单号 + 手机号后四位”，下一轮再合问“售后原因 + 联系方式”），禁止一次性抛出 3 个及以上表单式问题。
2. **连续补槽上限 `<= 4` 轮**：当 `followup_turns` 达到 `4` 且必填槽位仍未集齐时，强制触发**优雅降级退出**：告知用户当前仍缺少的必要信息，提供人工客服入口或自助查询指引，同时将 `followup_turns` 复位，防止死循环追问。
3. **槽位识别目标**：在 `ECOM-CORE-30` 及多轮对话回归集上，槽位提取与维护综合 **F1 >= 90.0%**，追问次数与问题数违规率为 **0%**。

---

## 6. 验收场景（GIVEN / WHEN / THEN）

### 场景 1：首轮单意图精准分流（AC-01）

- **GIVEN** 会话处于初始状态（`pending_intent="NONE"`，`handoff_trace=[]`），离线规则引擎或在线模型已就绪。
- **WHEN** 用户发送“帮我看看昨天买的耳机到哪了，订单号 ORD20261101001，手机尾号 4321”。
- **THEN** `triage_agent` 将 `pending_intent` 识别为 `"ORDER_LOGISTICS"`，提取 `active_order_no="ORD20261101001"` 与 `phone_last4="4321"`，并通过单次 Handoff（`hop_count=1`，`loop_count=0`）路由至 `order_logistics_agent` 完成查询。

### 场景 2：跨主题对话强制经 `triage_agent` 回退重路由（AC-01）

- **GIVEN** 上一轮由 `order_logistics_agent` 完成物流查询，`ConversationContext` 已持有 `active_order_no="ORD20261101001"` 与 `phone_last4="4321"`。
- **WHEN** 用户在同一会话继续发送“包裹好像破损了，我要申请换货”。
- **THEN** `order_logistics_agent` 识别到跨主题诉求并回退至 `triage_agent`，由 `triage_agent` 将 `pending_intent` 切换为 `"AFTER_SALES"`、`ticket_type` 提取为 `"EXCHANGE"` 后 Handoff 至 `after_sales_agent`（`hop_count=2 <= 3`，`loop_count=0`），且已有的 `active_order_no` 与 `phone_last4` 被直接复用，不重复询问。

### 场景 3：多轮动态追问节制与连续补槽上限保护（AC-02）

- **GIVEN** 用户触发 `AFTER_SALES` 意图但未提供任何订单号、手机号、问题摘要与联系方式（4 个缺失槽位）。
- **WHEN** `after_sales_agent` 发起第一轮补槽追问，且后续用户连续 4 轮均未提供有效信息（`followup_turns` 递增至 `4`）。
- **THEN** 每一轮追问的问题数均 `<= 2` 题，并更新 `asked_slots`；当第 4 轮仍未集齐必填槽位时，系统停止继续追问并输出清晰的人工/自助引导提示，不出现第 5 轮机械追问。

### 场景 4：超过 10 轮历史的长程保留与显式纠偏覆写（AC-02）

- **GIVEN** 用户在第 1 轮提供了 `active_order_no="ORD20261101001"` 和 `phone_last4="4321"`，随后又进行了 11 轮商品与政策咨询，第 1 轮原始消息已滑出 `W=10` 轮（20 条）滑动窗口。
- **WHEN** 用户在第 13 轮发送“帮我查下刚才那个订单，不对，不是 001 那个，改查 ORD20261105009，尾号还是刚才那个”。
- **THEN** 系统通过黑板保留 `phone_last4="4321"`（10 轮外保留率 100%），同时显式纠偏机制将 `active_order_no` 覆写为 `"ORD20261105009"` 并在 `slot_audit_log` 记录 `reason="overwrite"`，最终使用新订单号与原手机号尾号完成查询。

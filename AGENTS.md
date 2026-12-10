# Ecommerce-Support-Agent 仓库指南与工程约束

> **项目名称**：`Ecommerce-Support-Agent`（电商智能客服与运营 Agent 系统）  
> **当前状态**：`code_status = implemented`（M1–M3 全量已实现）｜ `evidence_status = PASS`（`scope = offline-code-baseline`，`run_id = 20261128T081000Z-release-hardening`），`TARGET_NOT_RUN`（`scope = online-llm-integration`、`scope = production-ops-readiness`）

---

## 项目目标

`Ecommerce-Support-Agent` 是面向单店铺（**数码影音与电脑外设自营店**）电商场景的智能客服与售后运营多 Agent 系统，基于纯 Python 3.11+、FastAPI、SQLAlchemy 2.x（SQLite WAL）与自研轻量可控多 Agent 编排引擎构建，不依赖外部低代码可视化编排平台。系统由总控分流 Agent（`triage_agent`）协同商品导购、订单物流、售后工单与店铺政策 4 个专家 Agent，围绕“售前选品咨询—订单物流追踪—售后工单创建—运营人工审批”形成完整业务闭环。所有状态流转通过共享槽位黑板（`ConversationContext`）、7 个白名单工具、双层安全护栏与结构化事件流（`AgentEvent`）进行程序化约束，兼顾在线 OpenAI 兼容模型推理与离线 `DeterministicRuleProvider` 确定性回退能力。

---

## 仓库结构

### 规划目录树

```text
Ecommerce-Support-Agent/
├── AGENTS.md                         # 本指南：项目目标、仓库结构、实现约束与验证入口
├── pyproject.toml                    # Python 3.11+ 依赖、pytest、coverage 与构建配置
├── .env.example                      # 环境变量模板（运行模式、LLM 开关、SQLite 路径、Token）
├── Dockerfile                        # 非 root 单 API worker 容器镜像定义
├── docker-compose.yml                # FastAPI 服务与 Streamlit 工作台编排配置
├── spec/                             # 系统规格说明书体系（10 份）
│   ├── specification.md              # 主规格：双轨状态、REQ-01..REQ-08、里程碑与 FUT-01..FUT-03
│   ├── acceptance_criteria.md        # AC-01..AC-08 量化验收标准与发布门禁
│   ├── traceability.md               # REQ <-> 能力子规格 <-> 源码 <-> 测试 <-> 证据全链路追溯
│   ├── capabilities/                 # 5 份核心能力子规格
│   │   ├── 01_routing_and_context.md # 意图分流、双向 Handoff 与 8 槽位黑板
│   │   ├── 02_ecommerce_tools_and_operations.md # 7 工具白名单、归属校验与售后运营闭环
│   │   ├── 03_policy_faq_retrieval.md # 店铺政策库、BM25 混合检索与 [FAQ:<doc_id>] 溯源
│   │   ├── 04_guardrails_and_runtime.md # 双层护栏、PII 脱敏、可控运行时与降级
│   │   └── 05_persistence_api_and_workbench.md # SQLite WAL、幂等、9 个 API 与双栏工作台
│   └── design/                       # 2 份架构与部署设计规格
│       ├── architecture.md           # 模块拓扑、核心数据模型与状态机设计
│       └── data_and_deployment.md    # 7 张 SQLite 表、种子数据规模与容器化部署
├── src/ecom_agent/                   # 核心业务与运行时源码包
│   ├── config.py                     # 运行模式（offline/online）、超时、阈值与路径配置
│   ├── agents/                       # 5 个专业 Agent 实现
│   │   ├── triage_agent.py           # 意图分流与双向 Handoff 调度
│   │   ├── product_agent.py          # 商品检索与参数对比推荐
│   │   ├── order_logistics_agent.py  # 订单状态与物流轨迹查询
│   │   ├── after_sales_agent.py      # 售后投诉分诊与工单受理
│   │   └── policy_faq_agent.py       # 店铺政策检索与引用答复
│   ├── runtime/                      # 自研可控多 Agent 编排底座
│   │   ├── orchestrator.py           # 路由循环、步数/工具预算、双向 Handoff 仲裁
│   │   ├── context_store.py          # 8 槽位 ConversationContext 黑板管理与纠偏
│   │   ├── events.py                 # AgentEvent 结构化事件流记录
│   │   └── llm_provider.py           # OpenAI 兼容在线适配器与 DeterministicRuleProvider
│   ├── tools/                        # 7 个白名单业务工具与校验层
│   │   ├── registry.py               # 工具白名单注册表（未注册 100% 拒绝）
│   │   ├── validator.py              # Pydantic v2 参数校验与归属权/状态约束
│   │   ├── product_tools.py          # search_products, get_product_detail
│   │   ├── order_tools.py            # lookup_order, get_logistics_trace
│   │   ├── ticket_tools.py           # create_service_ticket, query_ticket_status
│   │   └── faq_tools.py              # search_policy_faq
│   ├── knowledge/                    # 轻量本地政策知识库检索
│   │   ├── faq_loader.py             # policy_faq.json 加载与元数据完整性校验
│   │   ├── bm25_retriever.py         # BM25 + 关键词混合检索引擎
│   │   └── citation_verifier.py      # [FAQ:<doc_id>] 引用校验（零幻觉 ID）
│   ├── guardrails/                   # 双层安全护栏与隐私脱敏
│   │   ├── relevance_guard.py        # 越界/非电商问题拦截与礼貌拒答
│   │   ├── safety_injection_guard.py # 提示注入、越权指令与敏感套取防御
│   │   └── pii_redactor.py           # 11 位手机号/邮箱/密钥日志与导出脱敏
│   ├── db/                           # 数据持久化与种子初始化
│   │   ├── models.py                 # SQLAlchemy 2.x 7 张核心表模型
│   │   ├── repository.py             # 单事务原子提交、分页与幂等记录仓储
│   │   └── seed_data.py              # >=30 SKUs、>=20 订单与初始化装载
│   ├── api/                          # FastAPI 服务端入口
│   │   ├── app.py                    # 应用生命周期、异常处理与 CORS/Worker 约束
│   │   ├── schemas.py                # 请求/响应 Pydantic v2 模型
│   │   ├── auth.py                   # 运营 Bearer Token 鉴权（401）与会话归属校验（403）
│   │   └── routes.py                 # 9 个 /api/v1/* 路由实现
│   └── ui/                           # Streamlit 双栏可视化工作台（纯 API 客户端）
│       ├── streamlit_app.py          # 主界面布局（禁止直接导入 db/runtime/agents）
│       ├── api_client.py             # 唯一 FastAPI /api/v1/* HTTP 客户端
│       └── panels/                   # 3 个业务视图面板
│           ├── chat_view.py          # 顾客对话与订单/商品上下文展示
│           ├── agent_debug_panel.py  # AgentEvent 轨迹、Handoff 与槽位黑板透视
│           └── ops_ticket_panel.py   # 售后待审核工单列表与批准/驳回操作台
├── data/                             # 合成知识与业务种子数据
│   ├── policy_faq.json               # >=30 条店铺政策（覆盖 6 大类，PolicyFaqDocument 9 字段）
│   └── seed_catalog_orders.json      # >=30 个 SKU（数码影音与电脑外设 5 类目）与 >=20 笔订单（6 种状态）
├── eval/                             # 离线评测基准集与执行器
│   ├── ecom_core_30.json             # ECOM-CORE-30 核心分流与业务评测集
│   ├── ecom_ext_30.json              # ECOM-EXT-30 扩展多轮补槽与复杂场景集
│   ├── safety_redteam_20.json        # SAFETY-REDTEAM-20 红队安全与注入对抗集
│   └── eval_runner.py                # 离线评测指标计算器
├── scripts/                          # 运维与发布验证脚本
│   ├── init_db.py                    # SQLite WAL 初始化与幂等种子注入
│   └── verify_release.py             # 全量测试、覆盖率、评测与 7 份证据产物生成
└── tests/                            # 自动化测试套件（>=60 用例）
    ├── test_routing_and_context.py   # REQ-01 / REQ-02
    ├── test_ecommerce_tools.py       # REQ-03
    ├── test_policy_faq.py            # REQ-04
    ├── test_guardrails_and_runtime.py # REQ-05 / REQ-06
    ├── test_persistence_and_api.py   # REQ-07
    ├── test_workbench_boundary.py    # 工作台 AST 零直连边界测试
    └── test_verify_release.py        # 发布证据门禁与反造假负向测试
```

### 规格阅读导航

| 主题 | 规格入口 | 核心覆盖内容 |
| --- | --- | --- |
| 主规格与全局范围 | [spec/specification.md](spec/specification.md) | 双轨状态、`REQ-01..REQ-08`、系统不变量、里程碑、演进范围 |
| 量化验收与门禁 | [spec/acceptance_criteria.md](spec/acceptance_criteria.md) | `AC-01..AC-08` 量化门槛、发布拦截项与 7 份标准证据格式 |
| 全链路追溯矩阵 | [spec/traceability.md](spec/traceability.md) | `REQ` <-> 子规格 <-> 源码 <-> `AC` <-> 测试 <-> 证据 JSON 映射 |
| 路由与槽位黑板 | [spec/capabilities/01_routing_and_context.md](spec/capabilities/01_routing_and_context.md) | 5 个 Agent 职责、双向 Handoff 协议、8 槽位定义与多轮纠偏 |
| 电商工具与售后闭环 | [spec/capabilities/02_ecommerce_tools_and_operations.md](spec/capabilities/02_ecommerce_tools_and_operations.md) | 7 个白名单工具、订单归属校验、`PENDING_REVIEW` 工单审批 |
| 政策 FAQ 检索与溯源 | [spec/capabilities/03_policy_faq_retrieval.md](spec/capabilities/03_policy_faq_retrieval.md) | 6 类 >=30 条政策库、BM25 混合检索、`[FAQ:<doc_id>]` 强制校验 |
| 安全护栏与可控运行时 | [spec/capabilities/04_guardrails_and_runtime.md](spec/capabilities/04_guardrails_and_runtime.md) | 双层护栏、PII 脱敏、超时重试降级、步数预算与 `AgentEvent` |
| 持久化、API 与工作台 | [spec/capabilities/05_persistence_api_and_workbench.md](spec/capabilities/05_persistence_api_and_workbench.md) | SQLite WAL 事务、幂等、9 个 `/api/v1/*` 接口、Streamlit 边界 |
| 系统架构设计 | [spec/design/architecture.md](spec/design/architecture.md) | 分层架构、模块依赖规则、核心实体模型与工单/会话状态机 |
| 数据模型与部署设计 | [spec/design/data_and_deployment.md](spec/design/data_and_deployment.md) | 7 张 SQLite 表 DDL、合成数据规范、单 API worker 容器部署 |

---

## 实现约束

1. **可控路由与审批红线**
   - 仅允许存在 5 个编排 Agent：`triage_agent`、`product_agent`、`order_logistics_agent`、`after_sales_agent`、`policy_faq_agent`；单轮路由跳转不得超过 3 跳，严禁出现无终止循环（`0 loops`）。
   - `after_sales_agent` 仅可创建状态为 `PENDING_REVIEW` 的售后工单，严禁任何 Agent 或工具自动执行资金退款或扣减商品库存（`0 auto refund/inventory mutation`）；工单状态流转严格收紧为 `PENDING_REVIEW -> APPROVED/REJECTED` 与 `APPROVED -> RESOLVED`（禁止 `PENDING_REVIEW -> RESOLVED` 跳过审批），且必须经由 `POST /api/v1/ops/tickets/{ticket_no}/review` 执行（`reviewed_by` 由服务端从 `X-Operator-Token` 派生，并写入 `ops_review` 审计事件）。

2. **分层架构与单写入者边界**
   - Streamlit 工作台（`src/ecom_agent/ui/*`）严禁直接导入 `src/ecom_agent/db/*`、`src/ecom_agent/runtime/*` 或 `src/ecom_agent/agents/*`，所有数据读写与对话调用必须唯一通过 `ApiClient` 访问 FastAPI `/api/v1/*` 接口（通过 `test_workbench_boundary.py` 的 AST 静态检查门禁）。
   - SQLite（WAL 模式）仅允许单个 FastAPI API 进程作为写入者（`single API writer`），禁止通过增加多 API worker 并发写入同一本地 SQLite 文件。

3. **业务工具校验与 FAQ 溯源约束**
   - 工具注册表仅开放 7 个白名单工具：`search_products`、`get_product_detail`、`lookup_order`、`get_logistics_trace`、`create_service_ticket`、`query_ticket_status`、`search_policy_faq`，未注册工具调用必须 100% 拒绝。
   - 订单与工单查询/创建强制校验客户归属（`X-Customer-Id` 演示/测试买家身份 + `phone_last4` 双因子校验，`GET /api/v1/orders/{order_no}` 对买家侧同须核验 `phone_last4`），跨客户或核验失败 100% 拦截且零数据泄露；政策类答复必须通过 `citation_verifier` 校验，100% 附带合法 `[FAQ:<doc_id>]` 引用，严禁输出不存在的幻觉文档编号。

4. **双层安全护栏与 PII 脱敏**
   - 所有用户输入与模型输出必须经过 `relevance_guard` 与 `safety_injection_guard`：越界非电商闲聊拦截率 >= 95% 且误杀率 <= 2%；对抗提示注入、系统提示词套取与越权写入攻击必须实现 0 泄露、0 绕过写入、0 跨会话泄露。
   - 所有落库消息、审计事件（`AgentEvent`）、应用日志、导出文件及传给在线 `LLMProvider` 的上下文摘要均须经过 `pii_redactor` 脱敏处理（联系方式限定 11 位手机号或邮箱，严禁明文 PII 进入模型上下文，意外微信号亦按 `[REDACTED_WECHAT]` 兜底掩码）。

5. **短事务原子持久化、幂等与离线隔离**
   - 对话执行严格分为“只读加载 -> 内存编排与只读工具（不持有数据库写锁，售后建单仅暂存 `PendingTicketDraft`） -> 单次短事务原子提交”三阶段，严禁 SQLite 事务跨越 LLM 网络调用；写接口强制要求 `request_id`（新会话作用域 `chat:{customer_id}:__new__`），冲突载荷返回 HTTP `409`。
   - 在离线测试与基线验收模式（`offline`）下，必须强制使用 `DeterministicRuleProvider` 与本地独立临时 SQLite 库，外部网络/LLM 调用次数必须严格为 `0`；在线模式下须受单次 <= 15s 超时、<= 2 次重试约束，异常时 100% 降级并标记 `degraded=true`。

6. **量化验收门槛与反造假门禁**
   - 严禁通过删除断言、跳过用例（`skip`/`xfail`）、降低阈值或篡改评测输出伪造通过状态；`pytest` 须包含 >= 60 项测试且全绿，核心模块行覆盖率 >= 80%，`guardrails/` 与 `tools/validator.py` 分支覆盖率 >= 95%。
   - 未实际运行并完整产出 7 份合规证据 JSON 前，严禁将 `evidence_status` 宣称为 `PASS` 或已投产。

---

## 统一验证入口与工作流

### 日常开发工作流

1. **阅读对应规格**：修改任何模块前，先在[全链路追溯矩阵](spec/traceability.md)定位所属 `REQ`、能力子规格与关联测试。
2. **保持单仓增量验证**：涉及 UI 修改需同步验证 AST 边界测试；涉及工具或护栏修改需验证分支覆盖率 >= 95%。
3. **禁止跳过隔离环境**：离线验收必须清理外部 LLM API Key 或显式启用离线模式，确保零外网消费。

### 统一发布验证命令

所有基线交付与里程碑合并前，必须在项目根目录通过 `.venv` 虚拟环境执行统一发布门禁脚本：

```powershell
.\.venv\Scripts\python.exe -B -X utf8 scripts/verify_release.py --output-dir .artifacts/verification/<run_id>
```

验证脚本将按序执行环境隔离检查、数据库初始化、`pytest` 全量与覆盖率统计、`ECOM-CORE-30` / `ECOM-EXT-30` / `SAFETY-REDTEAM-20` 评测以及 FastAPI/持久化链路校验，并在 `--output-dir` 下生成 7 份标准证据产物：`manifest.json`、`pytest-report.json`、`coverage.json`、`eval-core.json`、`eval-extended.json`、`safety-redteam.json`、`api-persistence-check.json`。详细门禁标准见 [spec/acceptance_criteria.md](spec/acceptance_criteria.md)。

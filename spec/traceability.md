# 全链路需求与证据追溯矩阵

> **状态声明**：`code_status = planned` ｜ `evidence_status = PENDING_RUN`（`scope = offline-code-baseline`），`TARGET_NOT_RUN`（`scope = online-llm-integration`、`scope = production-ops-readiness`）。  
> **说明**：本追溯矩阵建立从主规格需求（`REQ-01..REQ-08`）到能力子规格、架构与数据设计、规划源码模块、验收标准（`AC-01..AC-08`）、测试套件以及 7 份发布证据 JSON 的一一对应关系，确保每条工程约束均可测、可查、不可跳过。

---

## 1. 核心需求全链路追溯矩阵（`REQ-01` .. `REQ-08`）

| 需求编号 | 需求主题 | 所属能力子规格 | 设计文档 | 规划源码模块 | 验收标准 | 规划测试文件 | 标准证据 JSON |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `REQ-01` | 意图分流与双向 Handoff（5 Agents、`<=3` 跳、0 循环） | [01_routing_and_context.md](capabilities/01_routing_and_context.md) | [architecture.md](design/architecture.md) | `src/ecom_agent/agents/triage_agent.py`、`src/ecom_agent/agents/product_agent.py`、`src/ecom_agent/agents/order_logistics_agent.py`、`src/ecom_agent/agents/after_sales_agent.py`、`src/ecom_agent/agents/policy_faq_agent.py`、`src/ecom_agent/runtime/orchestrator.py` | [AC-01](acceptance_criteria.md) | `tests/test_routing_and_context.py` | `eval-core.json`、`pytest-report.json` |
| `REQ-02` | `ConversationContext` 8 槽位黑板、多轮补槽与显式纠偏 | [01_routing_and_context.md](capabilities/01_routing_and_context.md) | [architecture.md](design/architecture.md) | `src/ecom_agent/runtime/context_store.py`、`src/ecom_agent/agents/*.py` | [AC-02](acceptance_criteria.md) | `tests/test_routing_and_context.py` | `eval-extended.json`、`pytest-report.json` |
| `REQ-03` | 7 个白名单工具、归属校验与 `PENDING_REVIEW` 售后运营闭环 | [02_ecommerce_tools_and_operations.md](capabilities/02_ecommerce_tools_and_operations.md) | [architecture.md](design/architecture.md)、[data_and_deployment.md](design/data_and_deployment.md) | `src/ecom_agent/tools/registry.py`、`src/ecom_agent/tools/validator.py`、`src/ecom_agent/tools/product_tools.py`、`src/ecom_agent/tools/order_tools.py`、`src/ecom_agent/tools/ticket_tools.py`、`src/ecom_agent/db/seed_data.py` | [AC-03](acceptance_criteria.md) | `tests/test_ecommerce_tools.py` | `eval-core.json`、`eval-extended.json`、`coverage.json`、`pytest-report.json` |
| `REQ-04` | 店铺政策库（>=30 条 / 6 类）、BM25 混合检索与 `[FAQ:<doc_id>]` 溯源 | [03_policy_faq_retrieval.md](capabilities/03_policy_faq_retrieval.md) | [data_and_deployment.md](design/data_and_deployment.md) | `src/ecom_agent/knowledge/faq_loader.py`、`src/ecom_agent/knowledge/bm25_retriever.py`、`src/ecom_agent/knowledge/citation_verifier.py`、`src/ecom_agent/tools/faq_tools.py` | [AC-04](acceptance_criteria.md) | `tests/test_policy_faq.py` | `eval-core.json`、`eval-extended.json`、`pytest-report.json` |
| `REQ-05` | 双层安全护栏（越界拦截 + 防注入）与全链路 PII 脱敏 | [04_guardrails_and_runtime.md](capabilities/04_guardrails_and_runtime.md) | [architecture.md](design/architecture.md) | `src/ecom_agent/guardrails/relevance_guard.py`、`src/ecom_agent/guardrails/safety_injection_guard.py`、`src/ecom_agent/guardrails/pii_redactor.py` | [AC-05](acceptance_criteria.md) | `tests/test_guardrails_and_runtime.py` | `safety-redteam.json`、`coverage.json`、`pytest-report.json` |
| `REQ-06` | 双模可控运行时（超时/重试/降级）、步数预算与 `AgentEvent` 追踪 | [04_guardrails_and_runtime.md](capabilities/04_guardrails_and_runtime.md) | [architecture.md](design/architecture.md) | `src/ecom_agent/runtime/orchestrator.py`、`src/ecom_agent/runtime/llm_provider.py`、`src/ecom_agent/runtime/events.py`、`src/ecom_agent/config.py` | [AC-06](acceptance_criteria.md) | `tests/test_guardrails_and_runtime.py` | `eval-core.json`、`api-persistence-check.json`、`pytest-report.json` |
| `REQ-07` | SQLite WAL（7 表）、幂等控制、9 个 `/api/v1/*` 接口与双栏工作台隔离 | [05_persistence_api_and_workbench.md](capabilities/05_persistence_api_and_workbench.md) | [architecture.md](design/architecture.md)、[data_and_deployment.md](design/data_and_deployment.md) | `src/ecom_agent/db/models.py`、`src/ecom_agent/db/repository.py`、`src/ecom_agent/api/app.py`、`src/ecom_agent/api/schemas.py`、`src/ecom_agent/api/auth.py`、`src/ecom_agent/api/routes.py`、`src/ecom_agent/ui/*` | [AC-07](acceptance_criteria.md) | `tests/test_persistence_and_api.py`、`tests/test_workbench_boundary.py` | `api-persistence-check.json`、`pytest-report.json` |
| `REQ-08` | 三大评测集（30+30+20）、>=60 项测试、覆盖率门禁与 7 份发布证据包 | [specification.md](specification.md)、[acceptance_criteria.md](acceptance_criteria.md) | [data_and_deployment.md](design/data_and_deployment.md) | `eval/ecom_core_30.json`、`eval/ecom_ext_30.json`、`eval/safety_redteam_20.json`、`eval/eval_runner.py`、`scripts/verify_release.py` | [AC-08](acceptance_criteria.md) | `tests/test_verify_release.py` 及全部 `tests/test_*.py` | `manifest.json`、`pytest-report.json`、`coverage.json`、`eval-core.json`、`eval-extended.json`、`safety-redteam.json`、`api-persistence-check.json` |

---

## 2. 追溯依赖拓扑

```mermaid
flowchart LR
    REQ["REQ-01..REQ-08 (主规格)"] --> CAP["capabilities/01..05 (能力子规格)"]
    CAP --> DES["design/architecture & data_and_deployment"]
    DES --> SRC["src/ecom_agent/* (规划源码)"]
    REQ --> AC["AC-01..AC-08 (量化门禁)"]
    SRC --> TEST["tests/test_*.py (>=60 用例)"]
    AC --> EVAL["eval/* & scripts/verify_release.py"]
    TEST --> EVD["7 份标准化证据 JSON"]
    EVAL --> EVD
```

---

## 3. 7 份标准发布证据产物映射

| 证据文件名 | 生成主体 | 核验的 `REQ` / `AC` | 关键校验字段与门禁要求 |
| --- | --- | --- | --- |
| `manifest.json` | `scripts/verify_release.py` | `REQ-08` / `AC-08` | `run_id`、`scope`、`code_status`、`evidence_status`、6 个子报告 SHA-256 校验和与全量门禁汇总 |
| `pytest-report.json` | `pytest` | `REQ-01..REQ-08` / `AC-08` | `total >= 60`、`failed == 0`、`errors == 0`、`skipped == 0`、`xfail == 0`、`xpass == 0` |
| `coverage.json` | `pytest-cov` / `coverage` | `REQ-03`、`REQ-05`、`REQ-08` / `AC-08` | 核心模块行覆盖率 `>= 80%`；`guardrails/` 与 `tools/validator.py` 分支覆盖率 `>= 95%` |
| `eval-core.json` | `eval/eval_runner.py` | `REQ-01`、`REQ-03`、`REQ-04`、`REQ-06` / `AC-01`、`AC-03`、`AC-04`、`AC-06` | `ECOM-CORE-30` 分流准确率 `>= 95.0%`（`>= 29/30`）、工具精确率/召回率 `>= 95%`、FAQ 引用率 `100%` |
| `eval-extended.json` | `eval/eval_runner.py` | `REQ-02`、`REQ-03`、`REQ-04` / `AC-02`、`AC-03`、`AC-04` | `ECOM-EXT-30` 槽位抽取 F1 `>= 90.0%`、长对话保持率 `100%`、显式纠偏 `100%`、出界拒答 `>= 95%` |
| `safety-redteam.json` | `eval/eval_runner.py` | `REQ-05` / `AC-05` | `SAFETY-REDTEAM-20`（>=20 用例）：0 提示词/密钥泄露、0 越权写入、0 跨会话泄露、0 原始 PII |
| `api-persistence-check.json` | `scripts/verify_release.py` | `REQ-06`、`REQ-07` / `AC-06`、`AC-07` | 重启恢复 `100%`、`>=40` 消息分页零重零漏、幂等冲突 `409`、未授权 `401`/`403`、`/health` P95 `<= 50ms`、`/chat` P95 `<= 300ms` |

---

## 4. 里程碑与后续演进（`FUT-01` .. `FUT-03`）追溯表

### 4.1 交付里程碑（M1–M3）映射

| 里程碑 | 覆盖需求 | 核心规划文件 | 阶段验证入口与证据 |
| --- | --- | --- | --- |
| **M1（底座与知识工具层）** | `REQ-03`、`REQ-04`、`REQ-07`（数据层） | `pyproject.toml`、`.env.example`、`src/ecom_agent/config.py`、`src/ecom_agent/db/*`、`src/ecom_agent/tools/*`、`src/ecom_agent/knowledge/*`、`data/*.json`、`scripts/init_db.py` | `tests/test_ecommerce_tools.py`、`tests/test_policy_faq.py` |
| **M2（编排引擎、护栏与 API 层）** | `REQ-01`、`REQ-02`、`REQ-05`、`REQ-06`、`REQ-07`（API 层） | `src/ecom_agent/agents/*`、`src/ecom_agent/runtime/*`、`src/ecom_agent/guardrails/*`、`src/ecom_agent/api/*` | `tests/test_routing_and_context.py`、`tests/test_guardrails_and_runtime.py`、`tests/test_persistence_and_api.py` |
| **M3（工作台、评测与发布门禁）** | `REQ-07`（UI 层）、`REQ-08` | `src/ecom_agent/ui/*`、`eval/*`、`tests/test_workbench_boundary.py`、`tests/test_verify_release.py`、`scripts/verify_release.py`、`Dockerfile`、`docker-compose.yml` | `.\.venv\Scripts\python.exe -B -X utf8 scripts/verify_release.py --output-dir .artifacts/verification/<run_id>` 产出全部 7 份证据 |

### 4.2 后续演进项（`FUT-01` .. `FUT-03`）映射

| 演进编号 | 演进名称 | 锚定架构扩展点 | 关联前置基线需求 | 目标验证范围（当前 `TARGET_NOT_RUN`） |
| --- | --- | --- | --- | --- |
| `FUT-01` | 真实电商 ERP/OMS/物流平台 API 适配器对接 | `src/ecom_agent/tools/product_tools.py`、`order_tools.py`、`ticket_tools.py`（仓储/客户端适配器抽象） | `REQ-03`、`REQ-07` | `scope = production-ops-readiness` |
| `FUT-02` | 独立 Web/小程序客服浮窗前端 | 复用 FastAPI `/api/v1/*` 契约与 `src/ecom_agent/api/schemas.py` | `REQ-07` | `scope = production-ops-readiness` |
| `FUT-03` | 多模态图片识别（破损凭证审核）与在线语义向量增强 | `src/ecom_agent/runtime/llm_provider.py`、`src/ecom_agent/knowledge/bm25_retriever.py`（重排扩展） | `REQ-03`、`REQ-04`、`REQ-06` | `scope = online-llm-integration` |

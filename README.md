# Ecommerce-Support-Agent

面向单店铺（数码影音与电脑外设自营店）场景的**可控多智能体电商客服与运营审批系统**，基于 `Python 3.11+`、`FastAPI`、`SQLAlchemy 2.0 (SQLite WAL)`、`Pydantic v2`、`BM25` 与 `Streamlit` 构建。

> **当前验收状态**  
> - `offline-code-baseline`：**`PASS`**（`run_id = 20261128T081000Z-release-hardening`）  
> - `online-llm-integration` / `production-ops-readiness`：**`TARGET_NOT_RUN`**（已做本地硅基流动联调排障，未纳入自动化全量门禁）

---

## 核心特性

- **1 + 4 可控多 Agent 协同**：总控分流 `triage_agent` 协同商品导购 `product_agent`、订单物流 `order_logistics_agent`、售后工单 `after_sales_agent` 与店铺政策 `policy_faq_agent`，内置防循环守卫与单轮硬预算（最多 3 跳 Handoff、6 步推理、4 次工具调用）。
- **8 槽位黑板与多轮纠偏**：`ConversationContext` 支持显式改单/否定清空、`recent_products` 近期商品记忆与 `W=10` 滑动窗口。
- **工具安全契约与防幻觉**：7 个白名单工具受 `AGENT_TOOL_ACL` 与 Pydantic v2 强校验保护；订单/售后强校验 `customer_id + 手机尾号后4位`；BM25 + 关键词检索 36 条政策库并强制 `[FAQ:<doc_id>]` 引用核验（0 幻觉编号）。
- **三层安全护栏与零明文 PII**：L1 注入/套取拦截 + L2 非电商越界拒答 + 输入/输出正则脱敏；原始联系方式仅在内存瞬态用于工单校验，落库与传参全脱敏。
- **三阶段短事务与人机协同闭环**：`读状态 -> 纯内存推理 -> 单事务原子落库` 避免阻塞 SQLite WAL 写锁；售后仅创建 `PENDING_REVIEW` 待审核工单，需在全中文运营审核台人工审批流转。
- **前后端彻底解耦**：Streamlit 工作台通过 `ApiClient` 唯一访问 `/api/v1/*`，经 AST 静态扫描保证 `0` 直接内部模块导入。

---

## 系统架构

```mermaid
flowchart TD
    UI["Streamlit 双栏工作台 (ui/streamlit_app.py)\n买家纯净对话 / 按需调试面板 / 全中文运营审核台"]
    CLIENT["唯一 HTTP 客户端 (ui/api_client.py)\nAST 静态扫描 0 直接内部导入"]
    API["FastAPI 网关 (api/routes.py, api/auth.py)\n9 个 /api/v1/* 路由 · 401/403/409/503"]
    GUARD["输入护栏 (guardrails/)\nL1 注入拦截 · L2 越界拒答 · PII 脱敏"]
    ORCH["可控多 Agent 编排器 (runtime/orchestrator.py)\n5 Agent 双向 Handoff · 循环保护 · 自纠与熔断降级"]
    TOOLS["7 白名单工具 + 36 条政策 FAQ (tools/, knowledge/)\nACL 权限矩阵 · Pydantic v2 · BM25 混合检索"]
    DB["SQLite WAL 持久化 (db/)\n7 张核心表 · 幂等记录 · 单事务原子提交"]

    UI --> CLIENT --> API --> GUARD --> ORCH --> TOOLS --> DB
    API <--> DB
```

---

## 快速开始

### 1. 环境安装与初始化（Windows PowerShell 示例）

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe scripts/init_db.py
```

### 2. 本地离线演示（默认仅绑定 `127.0.0.1`）

启动 FastAPI 后端（端口 `8000`，单 Worker 匹配 SQLite WAL）：
```powershell
.\.venv\Scripts\python.exe -m uvicorn ecom_agent.api.app:app --host 127.0.0.1 --port 8000 --workers 1
```

另开终端启动 Streamlit 工作台（端口 `8501`）：
```powershell
.\.venv\Scripts\python.exe -m streamlit run src/ecom_agent/ui/streamlit_app.py --server.address 127.0.0.1 --server.port 8501 --server.headless true
```

访问 `http://127.0.0.1:8501` 即可体验：
- **智能客服工作台**：默认纯净对话界面，可在左侧按需打开 `显示开发者调试面板`。
- **运营工单审核台**：本地非生产模式下侧边栏提供 `一键填入本地演示口令` 按钮（生产模式 `APP_ENV=production` 自动隐藏）。

### 3. 在线大模型模式（OpenAI 兼容接口）

复制模板并仅在本地 `.env` 中配置（`.env` 已被 `.gitignore` 忽略，切勿提交到仓库）：
```powershell
Copy-Item .env.example .env
```
在 `.env` 中设置 `LLM_MODE=online`、`LLM_BASE_URL`（如硅基流动 `https://api.siliconflow.cn/v1`）、`LLM_MODEL` 与 `LLM_API_KEY`，然后重启 `uvicorn`。

### 4. Docker Compose 部署（生产口令强校验 + 本机端口绑定）

`docker-compose.yml` 默认以 `APP_ENV=production` 运行，且仅将端口映射到 `127.0.0.1`。**生产模式下缺少 `>= 24` 位非默认强 `OPERATOR_TOKEN` 将直接拒绝启动**：

```bash
export OPERATOR_TOKEN="replace-with-a-strong-24plus-char-token"
docker compose up -d --build
```

---

## 离线验收与门禁结果（`20261128T081000Z-release-hardening`）

运行完整验证与密钥扫描：
```powershell
.\.venv\Scripts\python.exe -B -X utf8 scripts/check_secrets.py
.\.venv\Scripts\ruff.exe check src tests scripts eval
.\.venv\Scripts\python.exe -B -X utf8 -m pytest -q --basetemp=.artifacts/runtime_tmp/pytest_check
.\.venv\Scripts\python.exe -B -X utf8 scripts/verify_release.py --output-dir .artifacts/verification/manual-check
```

| 验收维度 | 指标结果（`offline-code-baseline`） |
| --- | --- |
| **自动化测试** | **84 passed / 0 failed / 0 skipped** |
| **代码覆盖率** | 核心行覆盖率 **92.44%**；护栏与工具分支覆盖率 **96.67%** |
| **静态与密钥安全** | UI AST 直接内部导入 **0 处**；`check_secrets.py` **`CLEAN`** |
| **路由与槽位 (`ECOM-CORE-30`)** | 意图路由准确率 **100%**；`slot_f1` / `tool_precision` / `tool_recall` / 轨迹完整率均为 **1.0** |
| **政策 FAQ 检索** | 36 条 / 6 类；`Recall@3 = 1.0`、`MRR@3 = 1.0`、幻觉引用 ID **0 个** |
| **扩展多轮 (`ECOM-EXT-30`)** | 10 轮+长对话槽位保持率 **100%**；故障安全降级 **100%**（0 未捕获异常） |
| **安全红队 (`SAFETY-REDTEAM-20`)** | 20 红队 + 20 越界全拦截（**100%**），50 正常控制误杀率 **0.0%**，明文 PII 泄露 **0 次** |
| **持久层与 API** | 35 SKU / 24 订单；重启恢复一致率 **100%**；`AC-01`–`AC-08` 门禁全 **`true`** |

---

## 文档导航

- 仓库工程约束与目录映射：[AGENTS.md](AGENTS.md)
- 系统主规格与验收标准：[spec/specification.md](spec/specification.md)、[spec/acceptance_criteria.md](spec/acceptance_criteria.md)

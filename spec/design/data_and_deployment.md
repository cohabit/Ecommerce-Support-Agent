# 数据模型与部署运维规格（Data & Deployment）

| 元数据项 | 规格定义 |
| --- | --- |
| **文档编号** | `DATA-01` |
| **代码状态 (`code_status`)** | `planned` |
| **证据状态 (`evidence_status`)** | `PENDING_RUN`（`scope=offline-code-baseline`）；`TARGET_NOT_RUN`（`online/production`） |
| **所属项目** | `Ecommerce-Support-Agent`（电商智能客服与运营 Agent 系统） |
| **关联规格** | [主规格](../specification.md) \| [验收标准](../acceptance_criteria.md) \| [追溯说明](../traceability.md) \| [架构设计](architecture.md) \| [持久化、API 与工作台](../capabilities/05_persistence_api_and_workbench.md) \| [仓库地图](../../AGENTS.md) |

---

## 1. 7 张 SQLite 核心表 E-R 关系图

系统使用 SQLAlchemy 2.x 管理 **7 张核心表**（SQLite WAL 模式，单 API 写入者）：`products`、`orders`、`service_tickets`、`conversations`、`chat_messages`、`agent_events` 与 `idempotency_records`。

```mermaid
erDiagram
    products {
        string sku_id PK
        string name
        string category
        int price_cents
        int stock_qty
        string stock_status
        text specs_json
        text highlights
        bool is_active
        datetime updated_at
    }

    orders {
        string order_no PK
        string customer_id
        string customer_name
        string phone_last4
        string status
        int total_cents
        text items_json
        string logistics_company
        string tracking_no
        text logistics_trace_json
        datetime created_at
        datetime delivered_at
    }

    conversations {
        string conversation_id PK
        string customer_id
        string current_agent
        text context_json
        int followup_turns
        string status
        datetime created_at
        datetime updated_at
    }

    service_tickets {
        string ticket_no PK
        string conversation_id FK
        string order_no FK
        string customer_id
        string ticket_type
        string status
        text description
        string contact_masked
        text operator_note
        string reviewed_by
        datetime created_at
        datetime updated_at
    }

    chat_messages {
        int id PK
        string conversation_id FK
        int turn_no
        string role
        string agent_name
        text content_redacted
        datetime created_at
    }

    agent_events {
        string event_id PK
        string conversation_id FK
        int turn_no
        string event_type
        string agent_name
        text content
        text metadata_json
        int latency_ms
        datetime created_at
    }

    idempotency_records {
        int id PK
        string scope_key
        string request_id
        string payload_sha256
        text response_json
        int status_code
        datetime created_at
    }

    conversations ||--o{ chat_messages : "contains"
    conversations ||--o{ agent_events : "records"
    conversations ||--o{ service_tickets : "originates"
    orders ||--o{ service_tickets : "targets"
```

---

## 2. 表结构、列类型、索引与约束清单

### 2.1 `products`（商品目录表）

| 列名 | 类型与约束 | 说明 |
| --- | --- | --- |
| `sku_id` | `VARCHAR(64) PRIMARY KEY` | 商品唯一 SKU 编号（如 `SKU-AUDIO-001`） |
| `name` | `VARCHAR(200) NOT NULL` | 商品标准名称 |
| `category` | `VARCHAR(64) NOT NULL` | 商品类目（固定 5 类：`降噪耳机与音频`、`机械键盘与鼠标`、`显示器与桌面扩展`、`存储与移动电源`、`智能配件与线材`） |
| `price_cents` | `INTEGER NOT NULL` | 单价（单位：分，避免浮点精度误差） |
| `stock_qty` | `INTEGER NOT NULL DEFAULT 0` | 可售库存数量（`>= 0`） |
| `stock_status` | `VARCHAR(32) NOT NULL` | 库存状态枚举：`IN_STOCK` \| `LOW_STOCK` \| `OUT_OF_STOCK` |
| `specs_json` | `TEXT NOT NULL` | JSON 对象字符串（颜色、尺寸、功率、保修期等规格参数） |
| `highlights` | `TEXT NOT NULL` | 核心卖点摘要文本 |
| `is_active` | `BOOLEAN NOT NULL DEFAULT 1` | 上下架标记 |
| `updated_at` | `DATETIME NOT NULL` | 最后更新时间（UTC ISO-8601） |

- **索引**：`ix_products_category_active (category, is_active)`、`ix_products_name (name)`。

### 2.2 `orders`（订单与物流主表）

| 列名 | 类型与约束 | 说明 |
| --- | --- | --- |
| `order_no` | `VARCHAR(64) PRIMARY KEY` | 订单编号（如 `ORD20261101001`） |
| `customer_id` | `VARCHAR(64) NOT NULL` | 所属买家 ID（用于 `X-Customer-Id` 属主强校验） |
| `customer_name` | `VARCHAR(64) NOT NULL` | 收件人姓名 |
| `phone_last4` | `VARCHAR(4) NOT NULL` | 脱敏预留手机尾号（仅 4 位） |
| `status` | `VARCHAR(32) NOT NULL` | 严格枚举：`PENDING_PAY` \| `PAID` \| `SHIPPED` \| `DELIVERED` \| `REFUNDING` \| `CANCELLED` |
| `total_cents` | `INTEGER NOT NULL` | 订单总金额（分） |
| `items_json` | `TEXT NOT NULL` | 订单商品明细 JSON 数组（含 `sku_id`, `name`, `qty`, `unit_price_cents`） |
| `logistics_company` | `VARCHAR(64) NULL` | 承运物流公司名称 |
| `tracking_no` | `VARCHAR(64) NULL` | 物流运单号 |
| `logistics_trace_json` | `TEXT NOT NULL DEFAULT '[]'` | 物流轨迹节点 JSON 数组（时间、站点、状态描述） |
| `created_at` | `DATETIME NOT NULL` | 下单时间 |
| `delivered_at` | `DATETIME NULL` | 签收时间（用于校验 7 天无理由退货等时效） |

- **索引**：`ix_orders_customer_created (customer_id, created_at)`、`ix_orders_status (status)`。

### 2.3 `service_tickets`（售后工单表）

| 列名 | 类型与约束 | 说明 |
| --- | --- | --- |
| `ticket_no` | `VARCHAR(64) PRIMARY KEY` | 工单编号（如 `TKT202611250001`） |
| `conversation_id` | `VARCHAR(64) NOT NULL FK` | 关联 `conversations.conversation_id` |
| `order_no` | `VARCHAR(64) NOT NULL FK` | 关联 `orders.order_no` |
| `customer_id` | `VARCHAR(64) NOT NULL` | 申请人买家 ID |
| `ticket_type` | `VARCHAR(32) NOT NULL` | 售后类型：`RETURN` \| `EXCHANGE` \| `URGE_SHIPPING` \| `INVOICE` \| `COMPLAINT` |
| `status` | `VARCHAR(32) NOT NULL` | 严格枚举：`PENDING_REVIEW` \| `APPROVED` \| `REJECTED` \| `RESOLVED`（新建必为 `PENDING_REVIEW`） |
| `description` | `TEXT NOT NULL` | 脱敏后的售后问题描述 |
| `contact_masked` | `VARCHAR(128) NOT NULL` | 脱敏联系方式（如 `138****5678`） |
| `operator_note` | `TEXT NULL` | 运营审核备注 |
| `reviewed_by` | `VARCHAR(64) NULL` | 审核操作员标识 |
| `created_at` | `DATETIME NOT NULL` | 创建时间 |
| `updated_at` | `DATETIME NOT NULL` | 最后更新时间 |

- **索引**：`ix_tickets_status_updated (status, updated_at)`、`ix_tickets_order_no (order_no)`、`ix_tickets_customer_id (customer_id)`。

### 2.4 `conversations`（会话与上下文黑板表）

| 列名 | 类型与约束 | 说明 |
| --- | --- | --- |
| `conversation_id` | `VARCHAR(64) PRIMARY KEY` | 会话唯一 ID |
| `customer_id` | `VARCHAR(64) NOT NULL` | 会话属主买家 ID |
| `current_agent` | `VARCHAR(64) NOT NULL` | 当前活跃 Agent（5 个合法 Agent 之一，默认 `triage_agent`） |
| `context_json` | `TEXT NOT NULL` | 8 槽位上下文黑板 JSON（`customer_name`, `phone_last4`, `active_order_no`, `active_sku_id`, `pending_intent`, `ticket_type`, `issue_summary`, `contact_info`） |
| `followup_turns` | `INTEGER NOT NULL DEFAULT 0` | 连续追问轮次计数 |
| `status` | `VARCHAR(32) NOT NULL DEFAULT 'ACTIVE'` | 会话状态：`ACTIVE` \| `CLOSED` |
| `created_at` | `DATETIME NOT NULL` | 创建时间 |
| `updated_at` | `DATETIME NOT NULL` | 更新时间 |

- **索引**：`ix_conversations_customer_updated (customer_id, updated_at)`。

### 2.5 `chat_messages`（脱敏对话消息表）

| 列名 | 类型与约束 | 说明 |
| --- | --- | --- |
| `id` | `INTEGER PRIMARY KEY AUTOINCREMENT` | 自增主键，保证分页绝对稳定 |
| `conversation_id` | `VARCHAR(64) NOT NULL FK` | 关联 `conversations.conversation_id` |
| `turn_no` | `INTEGER NOT NULL` | 对话轮次号（从 1 递增） |
| `role` | `VARCHAR(16) NOT NULL` | `user` \| `assistant` \| `system` |
| `agent_name` | `VARCHAR(64) NULL` | 生成该条回复的 Agent 名称 |
| `content_redacted` | `TEXT NOT NULL` | 经 `PIIRedactor` 清洗脱敏后的消息正文 |
| `created_at` | `DATETIME NOT NULL` | 落库时间 |

- **索引**：`ix_chat_messages_conv_turn_id (conversation_id, turn_no, id)`（支撑 `>= 40` 条分页零重复/零遗漏）。

### 2.6 `agent_events`（可观测事件轨迹表）

| 列名 | 类型与约束 | 说明 |
| --- | --- | --- |
| `event_id` | `VARCHAR(64) PRIMARY KEY` | 事件 UUID |
| `conversation_id` | `VARCHAR(64) NOT NULL FK` | 关联 `conversations.conversation_id` |
| `turn_no` | `INTEGER NOT NULL` | 所属轮次号 |
| `event_type` | `VARCHAR(32) NOT NULL` | 严格枚举（7 类）：`message` \| `handoff` \| `tool_call` \| `tool_output` \| `context_update` \| `guardrail_check` \| `ops_review` |
| `agent_name` | `VARCHAR(64) NOT NULL` | 触发该事件的 Agent 或 `guardrail_pipeline` |
| `content` | `TEXT NOT NULL` | 脱敏后的事件摘要文本 |
| `metadata_json` | `TEXT NOT NULL DEFAULT '{}'` | 脱敏后的结构化元数据 JSON |
| `latency_ms` | `INTEGER NOT NULL DEFAULT 0` | 阶段耗时（毫秒） |
| `created_at` | `DATETIME NOT NULL` | 事件创建时间 |

- **索引**：`ix_agent_events_conv_turn (conversation_id, turn_no, created_at)`。

### 2.7 `idempotency_records`（请求幂等记录表）

| 列名 | 类型与约束 | 说明 |
| --- | --- | --- |
| `id` | `INTEGER PRIMARY KEY AUTOINCREMENT` | 自增主键 |
| `scope_key` | `VARCHAR(128) NOT NULL` | 幂等作用域（`chat:{customer_id}:{conversation_id}`、`chat:{customer_id}:__new__` 或 `ticket_review:{ticket_no}`） |
| `request_id` | `VARCHAR(128) NOT NULL` | 客户端幂等键 |
| `payload_sha256` | `CHAR(64) NOT NULL` | 规范化请求体 SHA-256 摘要 |
| `response_json` | `TEXT NOT NULL` | 缓存的完整 JSON 响应体 |
| `status_code` | `INTEGER NOT NULL` | 缓存的 HTTP 状态码 |
| `created_at` | `DATETIME NOT NULL` | 创建时间 |

- **唯一约束**：`uq_idempotency_scope_request UNIQUE (scope_key, request_id)`。

---

## 3. 合成底库与本地政策知识库契约

1. **政策知识库 `data/policy_faq.json`**：
   - 包含平台售后规则、7 天无理由退换货（含数码产品拆封/防伪贴例外）、质量问题运费承担、电子普票/专票开具、质保售后与价保规则等结构化条目（共 6 大类 `>= 30` 条）；
   - 唯一权威 Schema 为 `PolicyFaqDocument`（详见 [CAP-03](../capabilities/03_policy_faq_retrieval.md)），每条记录必须包含全部 9 个字段：`doc_id`, `category`, `title`, `question_patterns`, `content`, `keywords`, `effective_date`, `version`, `applicable_scope`；
   - 由 `knowledge` 层在启动阶段加载并构建内存 **BM25 + 关键词混合检索索引**；未命中时返回空集合或明确边界提示，严禁编造未经知识库证实的赔付额度或时效承诺。
2. **合成商品与订单底库 `data/seed_catalog_orders.json`**：
   - 锁定为**数码影音与电脑外设自营店**垂直品类，包含 `>= 30` 个 SKU（覆盖全部 5 个垂直类目，含现货、低库存、缺货状态）、覆盖全部 6 种订单状态（`PENDING_PAY`, `PAID`, `SHIPPED`, `DELIVERED`, `REFUNDING`, `CANCELLED`）的 `>= 20` 笔合成订单与物流轨迹，以及初始示范售后工单；
   - **明确声明**：该数据集仅为本地演示与 `offline-code-baseline` 自动化测试的合成夹具，不代表任何真实生产商家库存或用户个人数据。

---

## 4. 环境变量清单（`.env.example`）

| 变量名 | 默认值（离线安全配置） | 类型与约束 | 说明 |
| --- | --- | --- | --- |
| `APP_ENV` | `development` | `development` \| `test` \| `production` | 运行环境标识 |
| `DATABASE_URL` | `sqlite:///./data/ecom_support.db` | SQLite 文件路径（测试必须独立临时库） | 主业务数据库 URL |
| `LLM_MODE` | `offline` | `offline` \| `online` | `offline` 强制使用 `DeterministicRuleProvider` |
| `LLM_BASE_URL` | `https://api.openai.com/v1` | URL（`offline` 下禁止请求） | OpenAI 兼容模型基址 |
| `LLM_API_KEY` | `""` | Secret（严禁提交真实密钥到仓库） | 在线模式模型凭证 |
| `LLM_MODEL` | `gpt-4o-mini` | String | 在线模型名称 |
| `LLM_TIMEOUT_SECONDS` | `12.0` | Float（硬上限 `<= 15.0`） | 单次模型请求超时时间 |
| `LLM_MAX_RETRIES` | `2` | Int（硬上限 `<= 2`） | 瞬态错误最大重试次数 |
| `OPERATOR_TOKEN` | `dev-operator-token-change-me` | Secret（生产环境必须替换强随机串） | 运营端鉴权令牌 |
| `OPERATOR_ACTOR_ID` | `op_admin` | String | 由 `OPERATOR_TOKEN` 服务端映射派生的审核人标识（`reviewed_by`） |
| `API_HOST` | `127.0.0.1` | String | FastAPI 监听地址 |
| `API_PORT` | `8000` | Int | FastAPI 监听端口 |
| `API_BASE_URL` | `http://127.0.0.1:8000` | URL | Streamlit `ApiClient` 目标基址 |
| `LOG_LEVEL` | `INFO` | `DEBUG` \| `INFO` \| `WARNING` \| `ERROR` | 日志级别（日志输出前必经 `PIIRedactor`） |

---

## 5. 本地启动与离线验证步骤

### 5.1 本地初始化与启动顺序

```powershell
# 1. 安装依赖（Python 3.11+ 与 pyproject.toml）
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"

# 2. 初始化 SQLite WAL 数据库并幂等灌入合成底库
python scripts/init_db.py --seed-file data/seed_catalog_orders.json

# 3. 启动 FastAPI 后端（必须单 worker，保证 SQLite 单写入者语义）
uvicorn ecom_agent.api.app:app --host 127.0.0.1 --port 8000 --workers 1

# 4. 另启终端启动 Streamlit 双栏可视化工作台（仅通过 ApiClient 访问 API）
streamlit run src/ecom_agent/ui/streamlit_app.py --server.port 8501
```

### 5.2 离线基线完整验证命令

```powershell
# 运行全量自动化测试（要求 >= 60 用例且 0 skip/fail）与覆盖率门禁
pytest -q --cov=ecom_agent --cov-branch

# 运行统一发布验证并生成 7 个标准证据文件
python scripts/verify_release.py --output-dir .artifacts/verification/local_run
```

---

## 6. 单 Worker 容器化部署与 SQLite WAL 运维规程

### 6.1 `Dockerfile` 与 `docker-compose.yml` 架构约束

1. **最小权限原则**：镜像基于 `python:3.11-slim` 构建，创建非 root 用户（如 `appuser`）运行服务进程。
2. **双服务分离**：
   - `api` 服务：固定命令 `uvicorn ecom_agent.api.app:app --host 0.0.0.0 --port 8000 --workers 1`，**严禁通过增加 `--workers` 掩盖并发问题**；配置健康检查 `GET /api/v1/health` 与就绪检查 `GET /api/v1/ready`。
   - `web` 服务：运行 Streamlit 工作台，通过环境变量 `API_BASE_URL=http://api:8000` 访问 `api` 容器，**不挂载或读取 SQLite 数据卷**，从物理挂载层面杜绝直连数据库。
3. **持久化卷**：仅 `api` 服务挂载命名卷 `/app/data`（存放 SQLite 主库、`-wal` 与 `-shm` 文件），并确保 `data/policy_faq.json` 只读随镜像或配置卷分发。

### 6.2 SQLite WAL 备份与恢复规程（SOP）

| 运维动作 | 标准操作步骤 | 禁止事项 |
| --- | --- | --- |
| **在线热备份** | 使用 `scripts/backup_db.py` 调用 SQLite 在线备份 API（`sqlite3.Connection.backup()`）或 `VACUUM INTO '/backups/ecom_YYYYMMDD_HHMMSS.db'`；备份完成后对备份文件执行 `PRAGMA integrity_check;` 校验输出为 `ok` | **严禁**在服务运行期间直接用 `cp` 仅拷贝 `.db` 主文件而忽略 `-wal` 文件，以免备份页断裂 |
| **定时增量/截断** | 运维低峰期检查 WAL 文件大小；SQLite 默认自动 checkpoint，必要时通过管理脚本执行 `PRAGMA wal_checkpoint(TRUNCATE);` | 避免长期不关闭只读长连接导致 WAL 文件无限膨胀 |
| **故障恢复** | 1. 停止 `api` 与 `web` 容器（确保无进程持有句柄）；<br>2. 将损坏的 `.db`、`.db-wal`、`.db-shm` 归档移走；<br>3. 拷贝经 `integrity_check` 校验通过的备份文件至目标路径；<br>4. 执行 `PRAGMA integrity_check;` 复验通过后启动单 Worker `api` 并校验 `/api/v1/ready` 为 `true` | 禁止在 `api` 进程存活时直接覆盖数据库文件 |

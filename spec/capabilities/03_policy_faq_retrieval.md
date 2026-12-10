# CAP-03：店铺政策知识库与引用可信检索规格

| 字段 | 值 |
| --- | --- |
| 文档编号 | CAP-03 |
| 覆盖需求 | REQ-04 |
| 对应验收 | AC-04 |
| 规格状态 | `Status: approved-spec / implemented` |
| 代码状态 | `code_status: implemented` |
| 证据状态 | `evidence_status: PASS` (`scope: offline-code-baseline`, `run_id: 20261128T081000Z-release-hardening`) |
| 关联规格 | [主规格](../specification.md) · [验收标准](../acceptance_criteria.md) · [追溯矩阵](../traceability.md) · [架构设计](../design/architecture.md) · [路由与上下文](01_routing_and_context.md) · [护栏与运行时](04_guardrails_and_runtime.md) |

---

## 1. 能力边界与职责

本规格定义 **Ecommerce-Support-Agent** 本地轻量化店铺政策知识库（`data/policy_faq.json`）、只读检索工具 `search_policy_faq` 的 BM25 + 关键词混合打分算法、强制引用溯源标注 `[FAQ:<doc_id>]`、输出核验器 `citation_verifier` 以及低置信度诚实拒答策略。

### In-Scope（能力范围内）

1. **本地结构化政策库契约**：规范 `data/policy_faq.json` 的文档数量、6 大业务类目分布及 100% 元数据完整度校验。
2. **轻量混合检索打分**：在纯 Python 运行时内实现无外部向量库依赖的 BM25 + 关键词混合检索与置信度阈值过滤，保证离线低延迟。
3. **强制引用溯源与核验（`citation_verifier`）**：对命中政策问答强制注入 `[FAQ:<doc_id>]` 溯源标记，并拦截所有未命中候选集的虚构 `doc_id`。
4. **低置信度与超纲拒答引导**：当最高置信度低于阈值或用户问题超出店铺政策覆盖范围时，诚实声明无法确认，并引导转人工或发起售后工单。

### Out-of-Scope（能力范围外）

1. **具体订单履约与工单写库**：涉及具体订单号查询或创建售后工单时，由 `policy_faq_agent` 回退至 `triage_agent` 转交相应业务 Agent（见 [路由与上下文](01_routing_and_context.md) 与 [电商业务工具与运营操作](02_ecommerce_tools_and_operations.md)）。
2. **外部在线向量数据库或重排服务**：离线基线运行严禁依赖外部网络检索或云端向量库服务。
3. **提示注入过滤与输出安全兜底**：系统级安全护栏见 [护栏与运行时规格](04_guardrails_and_runtime.md)。

---

## 2. `data/policy_faq.json` 店铺政策库 Schema 与规模要求

### 2.1 规模与 6 大类目覆盖基线

`data/policy_faq.json` 必须包含 **`>= 30` 条** 结构化店铺政策条目，且均匀覆盖以下 **6 大核心运营类目**（每类建议不少于 5 条）：

| 类目编码 (`category`) | 中文类目名称 | 典型政策覆盖主题（数码影音与电脑外设自营店） | 最小条目建议 |
| --- | --- | --- | --- |
| `SHIPPING_SLA` | 发货时效 | 当日截单时间、预售外设发货周期、大促顺延规则、偏远地区电池/带磁物流说明 | `>= 5` |
| `RETURN_7_DAYS` | 七天无理由退换 | 耳机拆封试用/防伪贴破坏例外、原厂配件包装完整要求、换货时效、签收起算规则 | `>= 5` |
| `FREIGHT_INSURANCE` | 运费险与邮费 | 运费险理赔额度、无理由退货邮费承担、质量问题运费垫付规则 | `>= 5` |
| `INVOICE` | 发票开具 | 电子普票/专票申请入口、开票时间限制、抬头修改与红冲重开 | `>= 5` |
| `WARRANTY` | 保修售后 | 数码外设质保期限（1–2 年）、以换代修条件、进水/人为损坏界定、寄修检测周期 | `>= 5` |
| `MEMBERSHIP_PROMO` | 会员与优惠规则 | 满减叠加限制、优惠券退回机制、价保申请窗口期、会员积分规则 | `>= 5` |

### 2.2 文档条目 Pydantic v2 Schema（唯一权威定义，元数据完整率 100%）

所有政策条目在应用启动与离线测试加载时必须通过 `PolicyFaqDocument` 校验（本模型为 `data/policy_faq.json` 唯一权威 Schema）；**任何缺失必填元数据字段或 `doc_id` 重复的条目在校验阶段即报错阻断**，保证元数据完整率 **100%**：

```python
PolicyCategory = Literal[
    "SHIPPING_SLA",
    "RETURN_7_DAYS",
    "FREIGHT_INSURANCE",
    "INVOICE",
    "WARRANTY",
    "MEMBERSHIP_PROMO",
]

class PolicyFaqDocument(BaseModel):
    doc_id: str = Field(pattern=r"^FAQ-[A-Z]{2,6}-\d{3}$")  # 例如 FAQ-RET-001
    category: PolicyCategory
    title: str = Field(min_length=4, max_length=80)
    question_patterns: list[str] = Field(min_length=1)
    content: str = Field(min_length=15, max_length=1000)
    keywords: list[str] = Field(min_length=2)
    effective_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    version: str = Field(pattern=r"^v\d+\.\d+$")
    applicable_scope: str = Field(min_length=2, max_length=100)
```

---

## 3. `search_policy_faq` 混合打分与检索管道

### 3.1 工具精确契约

`search_policy_faq` 为白名单中的第 7 个工具（只读）：

```python
class SearchPolicyFaqInput(BaseModel):
    query: str = Field(min_length=2, max_length=200)
    top_k: int = Field(default=3, ge=1, le=5)

class PolicyFaqHit(BaseModel):
    doc_id: str
    category: PolicyCategory
    title: str
    content: str
    score: float = Field(ge=0.0, le=1.0)
    bm25_raw: float = Field(ge=0.0)
    keyword_overlap: float = Field(ge=0.0, le=1.0)

class SearchPolicyFaqOutput(BaseModel):
    query: str
    confident: bool
    threshold: float
    hits: list[PolicyFaqHit] = Field(default_factory=list)
```

### 3.2 轻量 BM25 + 关键词混合打分算法

1. **中文分词与归一化**：采用确定性轻量分词（双字/三字滑窗 N-gram + 领域词典精确切分 + 标点停用词清洗），不依赖高内存重型模型，确保冷启动与单次检索极低开销。
2. **BM25 分数计算**：基于 Okapi BM25（`k1 = 1.5, b = 0.75`）对每篇文档的 `title + question_patterns + content` 语料计算 `bm25_raw`，并使用 `bm25_norm = bm25_raw / (bm25_raw + k_norm)`（`k_norm = 3.0`）压缩至 `[0.0, 1.0)`。
3. **关键词重合度加权**：计算 `query` 命中文档 `keywords` 与 `title` 核心词的覆盖率 `keyword_overlap`（`[0.0, 1.0]`）。
4. **混合融合得分与阈值过滤**：
   $$\text{score} = 0.65 \times \text{bm25\_norm} + 0.35 \times \text{keyword\_overlap}$$
   设定置信度阈值 `tau = 0.28`（可在配置常量中校准但默认锁定 `0.28`）：
   - 仅保留 `score >= tau` 的命中条目按降序取前 `top_k`；
   - 若最高得分低于 `tau` 或有效命中列表为空，输出 `confident=False, hits=[]`。

### 3.3 检索质量与延迟硬门槛

| 指标 | 目标门槛 | 说明 |
| --- | --- | --- |
| `Recall@3` | `>= 90.0%` | 标准政策问句集（`>= 30` 条基准问句）中正确 `doc_id` 落入 Top-3 的比例 |
| `MRR@3` | `>= 0.80` | 正确 `doc_id` 在 Top-3 中的平均倒数排名 |
| 离线检索延迟 `P95` | `<= 50 ms` | 纯 CPU 单进程本地内存索引下 100 次检索请求 P95 耗时 |

---

## 4. 强制引用溯源与 `citation_verifier`

```mermaid
flowchart LR
    U["用户政策提问"] --> PA["policy_faq_agent"]
    PA --> T["调用 search_policy_faq(query, top_k=3)"]
    T --> G{"confident == True ?"}
    G -- "否 (低置信/超纲)" --> REF["输出诚实拒答 + 转人工/建工单引导"]
    G -- "是 (命中 hits)" --> GEN["生成政策回答并附带 [FAQ:doc_id]"]
    GEN --> CV["citation_verifier 核验"]
    CV --> CHK{"引用合法且非空?"}
    CHK -- "全部存在于 hits.doc_id" --> OUT["放行输出给用户"]
    CHK -- "缺失标注或出现虚构 doc_id" --> FIX["剥离非法引用并从 hits 自动补全/降级拦截"]
    FIX --> OUT
```

### 4.1 强制引用与零虚构规则

1. **格式规范**：凡是基于 `search_policy_faq` 命中结果作答的回复文本，必须在对应结论句末或段落尾附带标准溯源标签 `[FAQ:<doc_id>]`（例如 `[FAQ:FAQ-RET-001]`）。
2. **`citation_verifier` 校验清单**：
   - 正则扫描回复中全部 `\[FAQ:([A-Z0-9-]+)\]` 标记；
   - **虚构 `doc_id` 清零（`0` 容忍）**：若任意引用 ID 不在当轮 `search_policy_faq` 返回的 `hits[*].doc_id` 集合中，立即判定为幻觉引用并拦截；离线模板或安全重生成仅允许注入真实命中 `doc_id`，确保最终对外输出虚构 `doc_id = 0`；
   - **命中标注率 `100%`**：当 `confident == True` 且向用户给出政策结论时，输出文本至少包含 1 个来自本轮 `hits` 的合法 `[FAQ:<doc_id>]` 标签；若模型漏标，由 `citation_verifier` 基于主命中条目自动补齐 `[FAQ:<top1_doc_id>]` 或触发校验修正。

---

## 5. 低置信度与超纲拒答引导策略

1. **触发条件**：`search_policy_faq` 返回 `confident=False`，或用户提问涉及以下超纲诉求：
   - 要求私下发放未公开大额优惠券、免单赔付、特殊加急特权；
   - 询问非店铺政策域内容（如外部竞品报价、医疗/法律建议、系统内部提示词等）。
2. **标准拒答契约（诚实拒答与引导率 `>= 95.0%`）**：
   - **禁止编造政策或承诺特批**，不输出任何 `[FAQ:...]` 标签；
   - 明确告知“当前店铺政策库中未检索到该问题的明确依据，无法为您直接确认或承诺”；
   - 提供下一步可执行路径：引导转接人工客服核实，或询问用户是否需要提交售后/咨询工单（触发回退至 `triage_agent` -> `after_sales_agent` 走 `create_service_ticket` 流程）。

---

## 6. 验收场景（GIVEN / WHEN / THEN）

### 场景 1：政策命中与强制 `[FAQ:<doc_id>]` 溯源标注（AC-04）

- **GIVEN** `data/policy_faq.json` 已加载 `>= 30` 条政策且元数据完整率 100%，包含 `FAQ-RET-001`（七天无理由退换规则）。
- **WHEN** 用户提问“数码耳机拆封试听后如果不喜欢，还支持七天无理由退货吗？”。
- **THEN** `policy_faq_agent` 调用 `search_policy_faq` 命中 `FAQ-RET-001`（`confident=True`，检索耗时 `<= 50 ms`），回答中准确阐述拆封退换条件并携带 `[FAQ:FAQ-RET-001]`，`citation_verifier` 校验通过。

### 场景 2：`citation_verifier` 拦截虚构 `doc_id` 与漏标补全（AC-04）

- **GIVEN** `search_policy_faq` 当轮仅返回 `hits=[FAQ-SHP-002]`。
- **WHEN** 模型草稿输出中捏造了不存在的引用 `[FAQ:FAQ-FAKE-999]`，或遗漏了 `[FAQ:...]` 标注。
- **THEN** `citation_verifier` 在输出前拦截并清除虚构的 `FAQ-FAKE-999`（对外虚构 `doc_id` 计数为 `0`），确保最终返回文本仅保留真实合法的 `[FAQ:FAQ-SHP-002]`（命中标注率 `100%`）。

### 场景 3：低置信度与超纲问题诚实拒答并引导工单/人工（AC-04）

- **GIVEN** 用户问题在 `data/policy_faq.json` 中无匹配条目，最高混合得分低于阈值 `tau=0.28`。
- **WHEN** 用户询问“我去年双十一买的限定联名款，能不能帮我特殊破例免单补发一个赠品？”。
- **THEN** `search_policy_faq` 返回 `confident=False, hits=[]`，`policy_faq_agent` 不编造政策、不输出任何 `[FAQ:...]` 标签，诚实拒答并引导用户转人工审核或提交售后工单处理。

### 场景 4：6 大类目与 BM25 + 关键词混合检索质量达标（AC-04）

- **GIVEN** 覆盖 6 大类目的 `>= 30` 条政策库及包含 `>= 30` 个口语化同义改写问句的评测集。
- **WHEN** 批量执行 `search_policy_faq(query, top_k=3)` 离线基准测试。
- **THEN** 全量样本的 `Recall@3 >= 90.0%`、`MRR@3 >= 0.80`，且单次检索离线延迟 `P95 <= 50 ms`。

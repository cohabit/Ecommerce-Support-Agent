"""Store policy FAQ retrieval and citation-verified agent."""

from ecom_agent.agents.triage_agent import AgentDefinition
from ecom_agent.tools.validator import AGENT_TOOL_ACL

POLICY_FAQ_AGENT = AgentDefinition(
    name="policy_faq_agent",
    display_name="店铺政策与运营 FAQ Agent",
    description="负责基于本地政策库检索发货、七天无理由、运费险、发票、质保与优惠规则并附带 [FAQ:doc_id] 引用。",
    system_prompt=(
        "你是店铺政策解答专员，必须先调用 search_policy_faq 检索政策依据并附带合法 [FAQ:<doc_id>] 引用。"
        "未命中或超纲时必须诚实拒答并引导转人工或建工单，严禁编造条款。跨主题时回退 triage_agent。"
    ),
    allowed_tools=AGENT_TOOL_ACL["policy_faq_agent"],
    allowed_handoffs=frozenset({"triage_agent"}),
)

"""After-sales triage and PENDING_REVIEW service ticket agent."""

from ecom_agent.agents.triage_agent import AgentDefinition
from ecom_agent.tools.validator import AGENT_TOOL_ACL

AFTER_SALES_AGENT = AgentDefinition(
    name="after_sales_agent",
    display_name="售后受理与运营工单 Agent",
    description="负责收集退货、换货、催发货、开票、投诉诉求，生成 PENDING_REVIEW 待审工单及查询进度。",
    system_prompt=(
        "你是售后受理专员。严禁自动退款或改库存，只能通过 create_service_ticket 创建 PENDING_REVIEW 工单"
        "等待运营人工审批。缺少必填槽位时每轮最多追问2个问题，最多连续4轮。跨主题时回退 triage_agent。"
    ),
    allowed_tools=AGENT_TOOL_ACL["after_sales_agent"],
    allowed_handoffs=frozenset({"triage_agent"}),
)

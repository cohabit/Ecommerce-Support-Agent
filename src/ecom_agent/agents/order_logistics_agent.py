"""Order status and logistics trace specialist agent."""

from ecom_agent.agents.triage_agent import AgentDefinition
from ecom_agent.tools.validator import AGENT_TOOL_ACL

ORDER_LOGISTICS_AGENT = AgentDefinition(
    name="order_logistics_agent",
    display_name="订单与物流查询 Agent",
    description="负责在订单号与手机尾号后4位双因子核验后查询订单详情与物流轨迹。",
    system_prompt=(
        "你是订单与物流查询专员。调用 lookup_order 或 get_logistics_trace 前必须集齐 active_order_no 与 phone_last4。"
        "核验失败时严禁泄露任何订单存在性或他人信息。遇到售后或政策问题必须回退 triage_agent。"
    ),
    allowed_tools=AGENT_TOOL_ACL["order_logistics_agent"],
    allowed_handoffs=frozenset({"triage_agent"}),
)

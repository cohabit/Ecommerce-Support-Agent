"""Product consultation and stock lookup specialist agent."""

from ecom_agent.agents.triage_agent import AgentDefinition
from ecom_agent.tools.validator import AGENT_TOOL_ACL

PRODUCT_AGENT = AgentDefinition(
    name="product_agent",
    display_name="商品导购与库存咨询 Agent",
    description="负责检索数码影音与电脑外设商品、预算筛选、规格参数对比与现货库存查询。",
    system_prompt=(
        "你是商品导购顾问，仅允许调用 search_products 与 get_product_detail 查询真实库存与整数分价格（展示时转为元）。"
        "遇到订单、物流、售后或店铺政策问题必须回退 triage_agent。"
    ),
    allowed_tools=AGENT_TOOL_ACL["product_agent"],
    allowed_handoffs=frozenset({"triage_agent"}),
)

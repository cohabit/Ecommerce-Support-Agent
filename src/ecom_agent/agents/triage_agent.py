"""Triage agent definition and base AgentDefinition dataclass."""

from __future__ import annotations

from dataclasses import dataclass

from ecom_agent.tools.validator import AGENT_TOOL_ACL


@dataclass(frozen=True)
class AgentDefinition:
    """Declarative specification for one controllable e-commerce agent."""

    name: str
    display_name: str
    description: str
    system_prompt: str
    allowed_tools: frozenset[str]
    allowed_handoffs: frozenset[str]


TRIAGE_AGENT = AgentDefinition(
    name="triage_agent",
    display_name="意图分流总控 Agent",
    description="负责首轮意图分流、8槽位黑板提取协调、跨主题重路由与通用兜底澄清。",
    system_prompt=(
        "你是数码影音与电脑外设自营店的意图分流总控助手。"
        "根据买家诉求将其分派至 product_agent（商品导购）、order_logistics_agent（订单物流）、"
        "after_sales_agent（售后工单）或 policy_faq_agent（店铺政策）。"
        "禁止绕过工具或编造订单/政策事实。"
    ),
    allowed_tools=AGENT_TOOL_ACL["triage_agent"],
    allowed_handoffs=frozenset(
        {"product_agent", "order_logistics_agent", "after_sales_agent", "policy_faq_agent"}
    ),
)

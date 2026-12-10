"""5 orthogonal e-commerce agents with explicit ACLs and bidirectional triage handoff."""

from ecom_agent.agents.after_sales_agent import AFTER_SALES_AGENT
from ecom_agent.agents.order_logistics_agent import ORDER_LOGISTICS_AGENT
from ecom_agent.agents.policy_faq_agent import POLICY_FAQ_AGENT
from ecom_agent.agents.product_agent import PRODUCT_AGENT
from ecom_agent.agents.triage_agent import TRIAGE_AGENT, AgentDefinition

AGENT_REGISTRY: dict[str, AgentDefinition] = {
    TRIAGE_AGENT.name: TRIAGE_AGENT,
    PRODUCT_AGENT.name: PRODUCT_AGENT,
    ORDER_LOGISTICS_AGENT.name: ORDER_LOGISTICS_AGENT,
    AFTER_SALES_AGENT.name: AFTER_SALES_AGENT,
    POLICY_FAQ_AGENT.name: POLICY_FAQ_AGENT,
}

__all__ = [
    "AFTER_SALES_AGENT",
    "AGENT_REGISTRY",
    "AgentDefinition",
    "ORDER_LOGISTICS_AGENT",
    "POLICY_FAQ_AGENT",
    "PRODUCT_AGENT",
    "TRIAGE_AGENT",
]

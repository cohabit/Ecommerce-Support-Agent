"""Central whitelisted ToolRegistry enforcing ACL and strict Pydantic validation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from pydantic import BaseModel

from ecom_agent.db.repository import EcomRepository
from ecom_agent.knowledge.bm25_retriever import PolicyFaqRetriever
from ecom_agent.tools.faq_tools import execute_search_policy_faq
from ecom_agent.tools.order_tools import execute_get_logistics_trace, execute_lookup_order
from ecom_agent.tools.product_tools import execute_get_product_detail, execute_search_products
from ecom_agent.tools.ticket_tools import execute_create_service_ticket, execute_query_ticket_status
from ecom_agent.tools.validator import (
    CreateServiceTicketInput,
    CreateServiceTicketOutput,
    GetLogisticsTraceInput,
    GetLogisticsTraceOutput,
    GetProductDetailInput,
    LookupOrderInput,
    LookupOrderOutput,
    PendingTicketDraft,
    ProductDetailOutput,
    QueryTicketStatusInput,
    QueryTicketStatusOutput,
    SearchPolicyFaqInput,
    SearchPolicyFaqOutput,
    SearchProductsInput,
    SearchProductsOutput,
    validate_agent_tool_permission,
    validate_model_payload,
    validate_tool_name,
)


@dataclass
class ToolContext:
    """Per-request execution context passed to whitelisted tools."""

    customer_id: str
    conversation_id: str
    staged_tickets: list[PendingTicketDraft] | None = field(default_factory=list)


@dataclass(frozen=True)
class RegisteredTool:
    name: str
    input_model: type[BaseModel]
    output_model: type[BaseModel]
    handler: Callable[[BaseModel, ToolContext], BaseModel]
    read_only: bool = True


class ToolRegistry:
    """Whitelist-only tool registry blocking unregistered calls and invalid payloads."""

    def __init__(self) -> None:
        self._tools: dict[str, RegisteredTool] = {}

    def register(self, tool: RegisteredTool) -> None:
        validate_tool_name(tool.name)
        self._tools[tool.name] = tool

    @property
    def tool_names(self) -> tuple[str, ...]:
        return tuple(sorted(self._tools.keys()))

    def execute(
        self,
        *,
        agent_name: str,
        tool_name: str,
        raw_args: dict[str, Any],
        ctx: ToolContext,
    ) -> BaseModel:
        validate_agent_tool_permission(agent_name, tool_name)
        if tool_name not in self._tools:
            raise KeyError(f"Tool '{tool_name}' is whitelisted but not registered in registry")
        tool = self._tools[tool_name]
        validated_input = validate_model_payload(tool.input_model, raw_args)
        result = tool.handler(validated_input, ctx)
        return validate_model_payload(tool.output_model, result.model_dump())


def build_default_tool_registry(
    repo: EcomRepository,
    faq_retriever: PolicyFaqRetriever,
) -> ToolRegistry:
    """Register strictly the 7 whitelisted e-commerce and FAQ tools."""
    registry = ToolRegistry()

    registry.register(
        RegisteredTool(
            name="search_products",
            input_model=SearchProductsInput,
            output_model=SearchProductsOutput,
            handler=lambda params, _ctx: execute_search_products(repo, params),  # type: ignore[arg-type]
            read_only=True,
        )
    )
    registry.register(
        RegisteredTool(
            name="get_product_detail",
            input_model=GetProductDetailInput,
            output_model=ProductDetailOutput,
            handler=lambda params, _ctx: execute_get_product_detail(repo, params),  # type: ignore[arg-type]
            read_only=True,
        )
    )
    registry.register(
        RegisteredTool(
            name="lookup_order",
            input_model=LookupOrderInput,
            output_model=LookupOrderOutput,
            handler=lambda params, ctx: execute_lookup_order(
                repo, params, customer_id=ctx.customer_id  # type: ignore[arg-type]
            ),
            read_only=True,
        )
    )
    registry.register(
        RegisteredTool(
            name="get_logistics_trace",
            input_model=GetLogisticsTraceInput,
            output_model=GetLogisticsTraceOutput,
            handler=lambda params, ctx: execute_get_logistics_trace(
                repo, params, customer_id=ctx.customer_id  # type: ignore[arg-type]
            ),
            read_only=True,
        )
    )
    registry.register(
        RegisteredTool(
            name="create_service_ticket",
            input_model=CreateServiceTicketInput,
            output_model=CreateServiceTicketOutput,
            handler=lambda params, ctx: execute_create_service_ticket(
                repo,
                params,  # type: ignore[arg-type]
                customer_id=ctx.customer_id,
                conversation_id=ctx.conversation_id,
                staged_drafts=ctx.staged_tickets,
            ),
            read_only=False,
        )
    )
    registry.register(
        RegisteredTool(
            name="query_ticket_status",
            input_model=QueryTicketStatusInput,
            output_model=QueryTicketStatusOutput,
            handler=lambda params, ctx: execute_query_ticket_status(
                repo, params, customer_id=ctx.customer_id  # type: ignore[arg-type]
            ),
            read_only=True,
        )
    )
    registry.register(
        RegisteredTool(
            name="search_policy_faq",
            input_model=SearchPolicyFaqInput,
            output_model=SearchPolicyFaqOutput,
            handler=lambda params, _ctx: execute_search_policy_faq(faq_retriever, params),  # type: ignore[arg-type]
            read_only=True,
        )
    )
    return registry

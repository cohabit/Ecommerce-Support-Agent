"""Strict Pydantic v2 schemas, contact validators, and ACL guards for the 7 tools."""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError, field_validator

from ecom_agent.knowledge.faq_loader import (
    PolicyCategory,
    PolicyFaqHit,
    SearchPolicyFaqOutput,
)

OrderStatus = Literal[
    "PENDING_PAY",
    "PAID",
    "SHIPPED",
    "DELIVERED",
    "REFUNDING",
    "CANCELLED",
]
TicketType = Literal["RETURN", "EXCHANGE", "URGE_SHIPPING", "INVOICE", "COMPLAINT"]
TicketStatus = Literal["PENDING_REVIEW", "APPROVED", "REJECTED", "RESOLVED"]

WHITELISTED_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "search_products",
        "get_product_detail",
        "lookup_order",
        "get_logistics_trace",
        "create_service_ticket",
        "query_ticket_status",
        "search_policy_faq",
    }
)

AGENT_TOOL_ACL: dict[str, frozenset[str]] = {
    "triage_agent": frozenset(),
    "product_agent": frozenset({"search_products", "get_product_detail"}),
    "order_logistics_agent": frozenset({"lookup_order", "get_logistics_trace"}),
    "after_sales_agent": frozenset(
        {"lookup_order", "create_service_ticket", "query_ticket_status"}
    ),
    "policy_faq_agent": frozenset({"search_policy_faq"}),
}

_CN_MOBILE_RE = re.compile(r"^1[3-9]\d{9}$")
_EMAIL_RE = re.compile(r"^[\w.+-]+@[\w-]+\.[\w.-]+$")


class UnregisteredToolError(PermissionError):
    """Raised when an unknown or non-whitelisted tool is requested."""


class ToolPermissionError(PermissionError):
    """Raised when an agent attempts to call a tool outside its ACL."""


class ToolValidationError(ValueError):
    """Raised when tool input or output fails Pydantic v2 schema validation."""


def validate_contact(contact: str) -> str:
    """Accept ONLY Chinese 11-digit mobile phone or email address."""
    cleaned = contact.strip()
    if _CN_MOBILE_RE.match(cleaned) or _EMAIL_RE.match(cleaned):
        return cleaned
    raise ValueError("contact must be a valid 11-digit mobile phone or email address")


def mask_contact(contact: str) -> str:
    """Mask validated phone number or email address for safe storage and display."""
    cleaned = validate_contact(contact)
    if _CN_MOBILE_RE.match(cleaned):
        return f"{cleaned[:3]}****{cleaned[-4:]}"
    local, domain = cleaned.split("@", 1)
    prefix = local[0] if local else "*"
    return f"{prefix}***@{domain}"


# ----------------------------------------------------------------------
# 1. search_products
# ----------------------------------------------------------------------


class SearchProductsInput(BaseModel):
    keyword: str = Field(min_length=1, max_length=64)
    category: str | None = Field(default=None, max_length=32)
    max_price_cents: int | None = Field(default=None, gt=0)
    limit: int = Field(default=5, ge=1, le=20)


class ProductSummary(BaseModel):
    sku_id: str = Field(pattern=r"^SKU-[A-Z0-9-]{4,20}$")
    name: str
    category: str
    price_cents: int = Field(ge=0)
    stock_qty: int = Field(ge=0)
    is_available: bool


class SearchProductsOutput(BaseModel):
    total_matched: int = Field(ge=0)
    items: list[ProductSummary]


# ----------------------------------------------------------------------
# 2. get_product_detail
# ----------------------------------------------------------------------


class GetProductDetailInput(BaseModel):
    sku_id: str = Field(pattern=r"^SKU-[A-Z0-9-]{4,20}$")

    @field_validator("sku_id", mode="before")
    @classmethod
    def _normalize_sku(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().upper()
        return value


class ProductDetailOutput(BaseModel):
    found: bool
    sku_id: str
    name: str | None = None
    category: str | None = None
    price_cents: int | None = None
    stock_qty: int | None = None
    specs: dict[str, str] = Field(default_factory=dict)
    highlights: str | None = None
    warranty_days: int | None = None
    return_policy_tag: str | None = None


# ----------------------------------------------------------------------
# 3. lookup_order
# ----------------------------------------------------------------------


class LookupOrderInput(BaseModel):
    order_no: str = Field(pattern=r"^ORD\d{8,12}$")
    phone_last4: str = Field(pattern=r"^\d{4}$")

    @field_validator("order_no", mode="before")
    @classmethod
    def _normalize_order_no(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().upper()
        return value


class OrderItemInfo(BaseModel):
    sku_id: str
    name: str
    quantity: int = Field(ge=1)
    unit_price_cents: int = Field(ge=0)


class LookupOrderOutput(BaseModel):
    verified: bool
    order_no: str
    status: OrderStatus | None = None
    total_cents: int | None = None
    created_at: str | None = None
    items: list[OrderItemInfo] = Field(default_factory=list)
    error_code: Literal["NONE", "NOT_FOUND_OR_DENIED"] = "NONE"


# ----------------------------------------------------------------------
# 4. get_logistics_trace
# ----------------------------------------------------------------------


class GetLogisticsTraceInput(BaseModel):
    order_no: str = Field(pattern=r"^ORD\d{8,12}$")
    phone_last4: str = Field(pattern=r"^\d{4}$")

    @field_validator("order_no", mode="before")
    @classmethod
    def _normalize_order_no(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().upper()
        return value


class LogisticsNode(BaseModel):
    timestamp: str
    location: str
    description: str


class GetLogisticsTraceOutput(BaseModel):
    verified: bool
    order_no: str
    logistics_company: str | None = None
    tracking_no: str | None = None
    current_status: str | None = None
    nodes: list[LogisticsNode] = Field(default_factory=list)
    error_code: Literal["NONE", "NOT_FOUND_OR_DENIED", "NOT_SHIPPED"] = "NONE"


# ----------------------------------------------------------------------
# 5. create_service_ticket
# ----------------------------------------------------------------------


class CreateServiceTicketInput(BaseModel):
    order_no: str = Field(pattern=r"^ORD\d{8,12}$")
    phone_last4: str = Field(pattern=r"^\d{4}$")
    ticket_type: TicketType
    description: str = Field(min_length=4, max_length=300)
    contact: str = Field(min_length=6, max_length=64)

    @field_validator("order_no", mode="before")
    @classmethod
    def _normalize_order_no(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().upper()
        return value

    @field_validator("description")
    @classmethod
    def _strip_description(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 4:
            raise ValueError("description must contain at least 4 non-whitespace characters")
        return cleaned

    @field_validator("contact")
    @classmethod
    def _check_contact(cls, value: str) -> str:
        return validate_contact(value)


class CreateServiceTicketOutput(BaseModel):
    created: bool
    ticket_no: str | None = None
    status: TicketStatus | None = None
    order_no: str
    ticket_type: TicketType
    contact_masked: str | None = None
    error_code: Literal["NONE", "NOT_FOUND_OR_DENIED", "VALIDATION_ERROR"] = "NONE"


class PendingTicketDraft(BaseModel):
    """Staged in-memory ticket draft created in Phase 2 and committed in Phase 3."""

    ticket_no: str
    order_no: str
    phone_last4: str
    ticket_type: TicketType
    description: str
    contact_masked: str
    status: Literal["PENDING_REVIEW"] = "PENDING_REVIEW"


# ----------------------------------------------------------------------
# 6. query_ticket_status
# ----------------------------------------------------------------------


class QueryTicketStatusInput(BaseModel):
    ticket_no: str | None = Field(default=None, pattern=r"^TKT\d{8,14}$")
    order_no: str | None = Field(default=None, pattern=r"^ORD\d{8,12}$")
    phone_last4: str | None = Field(default=None, pattern=r"^\d{4}$")

    @field_validator("ticket_no", "order_no", mode="before")
    @classmethod
    def _normalize_ids(cls, value: Any) -> Any:
        if isinstance(value, str):
            stripped = value.strip().upper()
            return stripped or None
        return value


class TicketRecordSummary(BaseModel):
    ticket_no: str
    order_no: str
    ticket_type: TicketType
    status: TicketStatus
    created_at: str
    updated_at: str
    operator_note: str | None = None


class QueryTicketStatusOutput(BaseModel):
    verified: bool
    tickets: list[TicketRecordSummary] = Field(default_factory=list)
    error_code: Literal["NONE", "MISSING_AUTH", "NOT_FOUND_OR_DENIED"] = "NONE"


# ----------------------------------------------------------------------
# 7. search_policy_faq
# ----------------------------------------------------------------------


class SearchPolicyFaqInput(BaseModel):
    query: str = Field(min_length=2, max_length=200)
    top_k: int = Field(default=3, ge=1, le=5)


__all_policy_models__ = (PolicyCategory, PolicyFaqHit, SearchPolicyFaqOutput)


# ----------------------------------------------------------------------
# Validation helpers
# ----------------------------------------------------------------------


def validate_tool_name(tool_name: str) -> str:
    """Reject any tool not explicitly listed in WHITELISTED_TOOL_NAMES."""
    if tool_name not in WHITELISTED_TOOL_NAMES:
        raise UnregisteredToolError(f"Unregistered tool '{tool_name}' is blocked by whitelist")
    return tool_name


def validate_agent_tool_permission(agent_name: str, tool_name: str) -> None:
    """Ensure the calling agent has explicit ACL permission for the whitelisted tool."""
    validate_tool_name(tool_name)
    allowed = AGENT_TOOL_ACL.get(agent_name)
    if allowed is None:
        raise ToolPermissionError(f"Unknown agent '{agent_name}' cannot execute tools")
    if tool_name not in allowed:
        raise ToolPermissionError(
            f"Agent '{agent_name}' is not permitted to invoke tool '{tool_name}'"
        )


def validate_model_payload(schema_cls: type[BaseModel], raw_args: dict[str, Any]) -> BaseModel:
    """Validate raw tool arguments against a strict Pydantic v2 schema."""
    try:
        return schema_cls.model_validate(raw_args)
    except ValidationError as exc:
        raise ToolValidationError(f"Schema validation failed for {schema_cls.__name__}: {exc}") from exc

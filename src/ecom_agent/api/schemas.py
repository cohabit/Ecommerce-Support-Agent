"""Pydantic v2 request and response DTOs for the 9 /api/v1/* endpoints."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from ecom_agent.tools.validator import TicketStatus, TicketType


class HealthResponse(BaseModel):
    status: str
    service: str
    llm_mode: str


class ReadyResponse(BaseModel):
    ready: bool
    db_ok: bool
    knowledge_loaded: bool
    wal_mode: str
    storage_writable: bool = True


class TurnPerformanceSummary(BaseModel):
    """Per-turn performance and runtime-guard summary (milliseconds)."""

    total_ms: float
    provider_ms: float = 0.0
    tool_ms: float = 0.0
    db_commit_ms: float | None = None
    handoff_hops: int = 0
    tools_used: int = 0
    steps_used: int = 0
    degraded: bool = False
    routing_loops: int = 0
    loop_guard_attempts: int = 0
    loop_guard_triggered: bool = False


class ChatRequest(BaseModel):
    conversation_id: str | None = Field(default=None, min_length=1, max_length=64)
    message: str = Field(min_length=1, max_length=2000)
    request_id: str = Field(min_length=8, max_length=128)


class ChatResponse(BaseModel):
    conversation_id: str
    turn_no: int
    reply: str
    current_agent: str
    context_slots: dict[str, Any]
    degraded: bool
    guardrail_blocked: bool
    events_count: int
    perf_summary: TurnPerformanceSummary | None = None
    last_created_ticket: dict[str, Any] | None = None


class ChatMessageDTO(BaseModel):
    id: int
    turn_no: int
    role: str
    agent_name: str | None = None
    content_redacted: str
    created_at: str


class ConversationHistoryResponse(BaseModel):
    conversation_id: str
    total: int
    limit: int
    offset: int
    has_more: bool
    items: list[ChatMessageDTO]


class AgentEventDTO(BaseModel):
    event_id: str
    turn_no: int
    event_type: str
    agent_name: str
    content: str
    metadata_json: dict[str, Any]
    latency_ms: int
    created_at: str


class ConversationTraceResponse(BaseModel):
    conversation_id: str
    current_agent: str
    context_slots: dict[str, Any]
    events: list[AgentEventDTO]
    perf_summary: TurnPerformanceSummary | None = None
    last_created_ticket: dict[str, Any] | None = None


class ProductItemDTO(BaseModel):
    sku_id: str
    name: str
    category: str
    price_cents: int
    stock_qty: int
    stock_status: str
    highlights: str
    is_active: bool


class ProductListResponse(BaseModel):
    total: int
    items: list[ProductItemDTO]


class OrderResponseDTO(BaseModel):
    order_no: str
    customer_name: str
    phone_last4: str
    status: str
    total_cents: int
    items: list[dict[str, Any]]
    logistics_company: str | None = None
    tracking_no: str | None = None
    logistics_trace: list[dict[str, Any]]
    created_at: str
    delivered_at: str | None = None


class ServiceTicketDTO(BaseModel):
    ticket_no: str
    conversation_id: str
    order_no: str
    customer_id: str
    ticket_type: TicketType
    status: TicketStatus
    description: str
    contact_masked: str
    operator_note: str | None = None
    reviewed_by: str | None = None
    created_at: str
    updated_at: str


class OpsTicketListResponse(BaseModel):
    total: int
    items: list[ServiceTicketDTO]


class TicketReviewRequest(BaseModel):
    action: Literal["APPROVED", "REJECTED", "RESOLVED"]
    operator_note: str | None = Field(default=None, max_length=500)
    request_id: str = Field(min_length=8, max_length=128)

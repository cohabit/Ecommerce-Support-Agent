"""All 9 /api/v1/* FastAPI routes implementing 3-phase short commits and dual-factor auth."""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Header, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse

from ecom_agent.api.auth import compute_payload_sha256, require_customer_id, verify_operator_token
from ecom_agent.api.schemas import (
    AgentEventDTO,
    ChatMessageDTO,
    ChatRequest,
    ChatResponse,
    ConversationHistoryResponse,
    ConversationTraceResponse,
    HealthResponse,
    OpsTicketListResponse,
    OrderResponseDTO,
    ProductItemDTO,
    ProductListResponse,
    ReadyResponse,
    ServiceTicketDTO,
    TicketReviewRequest,
    TurnPerformanceSummary,
)
from ecom_agent.config import AppSettings
from ecom_agent.db.repository import (
    EcomRepository,
    IdempotencyConflictError,
    PendingTicketDraftData,
    TicketNotFoundError,
    TicketStateConflictError,
)
from ecom_agent.guardrails.pii_redactor import redact_text
from ecom_agent.runtime.context_store import ConversationContext
from ecom_agent.runtime.orchestrator import SLIDING_WINDOW_TURNS, AgentOrchestrator
from ecom_agent.tools.validator import TicketStatus, TicketType

router = APIRouter(prefix="/api/v1")
logger = logging.getLogger("ecom_agent.api")

_PHONE_LAST4_RE = re.compile(r"^\d{4}$")


def log_event(
    event: str,
    *,
    level: int = logging.WARNING,
    extra_secrets: tuple[str, ...] = (),
    **fields: Any,
) -> None:
    """Emit one structured JSON log line; every string value passes through the PII redactor."""
    safe: dict[str, Any] = {"event": event}
    for key, value in fields.items():
        if isinstance(value, str):
            safe[key], _ = redact_text(value, extra_secrets=extra_secrets)
        else:
            safe[key] = value
    logger.log(level, json.dumps(safe, ensure_ascii=False, default=str))


def _perf_from_metadata(meta: dict[str, Any]) -> TurnPerformanceSummary | None:
    perf = meta.get("perf_summary")
    if not isinstance(perf, dict):
        return None
    return TurnPerformanceSummary(
        total_ms=float(perf.get("orchestration_ms", 0.0)),
        provider_ms=float(perf.get("provider_ms", 0.0)),
        tool_ms=float(perf.get("tool_ms", 0.0)),
        db_commit_ms=None,
        handoff_hops=int(perf.get("handoff_hops", 0)),
        tools_used=int(perf.get("tools_used", 0)),
        steps_used=int(perf.get("steps_used", 0)),
        degraded=bool(perf.get("degraded", False)),
        routing_loops=int(perf.get("routing_loops", 0)),
        loop_guard_attempts=int(perf.get("loop_guard_attempts", 0)),
        loop_guard_triggered=bool(perf.get("loop_guard_triggered", False)),
    )


def _get_state(request: Request) -> tuple[AppSettings, EcomRepository, AgentOrchestrator, bool]:
    state = request.app.state
    return state.settings, state.repo, state.orchestrator, state.knowledge_loaded


def _require_operator(request: Request, x_operator_token: str | None) -> str:
    settings, _, _, _ = _get_state(request)
    actor = verify_operator_token(x_operator_token, settings)
    if actor is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing X-Operator-Token",
        )
    return actor


@router.get("/health", response_model=HealthResponse)
def health(request: Request) -> HealthResponse:
    settings, _, _, _ = _get_state(request)
    return HealthResponse(
        status="ok",
        service="ecommerce-support-agent",
        llm_mode=settings.llm_mode,
    )


@router.get("/ready", response_model=ReadyResponse)
def ready(request: Request) -> ReadyResponse | JSONResponse:
    settings, repo, _, knowledge_loaded = _get_state(request)
    try:
        db_info = repo.check_ready()
    except Exception as exc:
        log_event(
            "ready_check_failed",
            stage="ready",
            exc_type=type(exc).__name__,
            detail_redacted=str(exc)[:200],
        )
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "ready": False,
                "db_ok": False,
                "storage_writable": False,
                "knowledge_loaded": knowledge_loaded,
                "wal_mode": "",
                "detail": "DATABASE_UNAVAILABLE",
            },
        )

    storage_writable = bool(db_info.get("storage_writable", False))
    is_ready = bool(
        db_info["db_ok"] and db_info["wal_mode"] == "wal" and storage_writable and knowledge_loaded
    )
    if not is_ready:
        detail = "STORAGE_READONLY" if not storage_writable else "SERVICE_DEPENDENCIES_NOT_READY"
        log_event(
            "ready_check_failed",
            stage="ready",
            storage_writable=storage_writable,
            storage_error=db_info.get("storage_error"),
            wal_mode=str(db_info.get("wal_mode", "")),
            knowledge_loaded=knowledge_loaded,
        )
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "ready": False,
                "db_ok": bool(db_info.get("db_ok", False)),
                "storage_writable": storage_writable,
                "knowledge_loaded": knowledge_loaded,
                "wal_mode": str(db_info.get("wal_mode", "")),
                "detail": detail,
            },
        )
    return ReadyResponse(
        ready=True,
        db_ok=True,
        knowledge_loaded=knowledge_loaded,
        wal_mode=db_info["wal_mode"],
        storage_writable=True,
    )


@router.post("/chat", response_model=ChatResponse)
def chat(
    req: ChatRequest,
    request: Request,
    x_customer_id: str | None = Header(default=None, alias="X-Customer-Id"),
) -> ChatResponse:
    customer_id = require_customer_id(x_customer_id)
    settings, repo, orchestrator, _ = _get_state(request)

    if not req.message.strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Message must not be blank",
        )

    # Phase 1: Short read-only check (idempotency + conversation ownership + window load)
    scope_key = (
        f"chat:{customer_id}:{req.conversation_id}"
        if req.conversation_id
        else f"chat:{customer_id}:__new__"
    )
    payload_sha = compute_payload_sha256(
        {
            "customer_id": customer_id,
            "conversation_id": req.conversation_id,
            "message": req.message,
        }
    )

    try:
        hit = repo.check_idempotency(
            scope_key=scope_key,
            request_id=req.request_id,
            payload_sha256=payload_sha,
        )
    except IdempotencyConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    if hit is not None:
        return ChatResponse.model_validate(hit.response)

    if req.conversation_id:
        conv = repo.get_conversation(req.conversation_id)
        if conv is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")
        if conv.customer_id != customer_id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Cross-session access denied")
        conversation_id = conv.conversation_id
        current_agent = conv.current_agent
        context = ConversationContext.model_validate_json(conv.context_json)
        total_msgs, _ = repo.get_messages_paginated(conversation_id, limit=1, offset=0)
        turn_no = (total_msgs // 2) + 1
        recent = repo.get_recent_messages(conversation_id, limit=SLIDING_WINDOW_TURNS * 2)
        history_msgs = [{"role": m.role, "content": m.content_redacted} for m in recent]
    else:
        conversation_id = f"conv_{uuid4().hex[:16]}"
        current_agent = "triage_agent"
        context = ConversationContext()
        turn_no = 1
        history_msgs = []

    # Phase 2: Pure in-memory orchestration & read-only tools (zero SQLite write locks)
    turn_res = orchestrator.run_turn(
        customer_id=customer_id,
        conversation_id=conversation_id,
        turn_no=turn_no,
        user_message=req.message,
        current_agent=current_agent,
        context=context,
        history_messages=history_msgs,
    )

    response_obj = ChatResponse(
        conversation_id=conversation_id,
        turn_no=turn_no,
        reply=turn_res.reply,
        current_agent=turn_res.current_agent,
        context_slots=turn_res.updated_context.eight_slots_dict(),
        degraded=turn_res.degraded,
        guardrail_blocked=turn_res.guardrail_blocked,
        events_count=len(turn_res.events),
        perf_summary=TurnPerformanceSummary(
            total_ms=round(turn_res.orchestration_ms, 3),
            provider_ms=round(turn_res.provider_ms, 3),
            tool_ms=round(turn_res.tool_ms, 3),
            db_commit_ms=None,
            handoff_hops=turn_res.handoff_hops,
            tools_used=turn_res.tools_used,
            steps_used=turn_res.steps_used,
            degraded=turn_res.degraded,
            routing_loops=turn_res.routing_loops,
            loop_guard_attempts=turn_res.loop_guard_attempts,
            loop_guard_triggered=turn_res.loop_guard_attempts > 0,
        ),
        last_created_ticket=turn_res.updated_context.created_ticket_summary(),
    )
    response_payload = response_obj.model_dump()

    draft_data = [
        PendingTicketDraftData(
            ticket_no=d.ticket_no,
            order_no=d.order_no,
            phone_last4=d.phone_last4,
            ticket_type=d.ticket_type,
            description=d.description,
            contact_masked=d.contact_masked,
        )
        for d in turn_res.staged_tickets
    ]

    # Phase 3: Single short atomic write commit (< 20 ms)
    t_commit_start = time.perf_counter()
    try:
        committed = repo.commit_chat_turn_atomic(
            conversation_id=conversation_id,
            customer_id=customer_id,
            current_agent=turn_res.current_agent,
            context_json=turn_res.updated_context.model_dump_json(),
            followup_turns=turn_res.updated_context.followup_turns,
            turn_no=turn_no,
            user_message_redacted=turn_res.user_message_redacted,
            assistant_message_redacted=turn_res.reply,
            events=turn_res.events,
            pending_tickets=draft_data,
            scope_key=scope_key,
            request_id=req.request_id,
            payload_sha256=payload_sha,
            response_payload=response_payload,
        )
    except IdempotencyConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except Exception as exc:
        log_event(
            "chat_commit_failed",
            extra_secrets=tuple(s for s in (settings.llm_api_key, settings.operator_token) if s),
            stage="phase3_commit",
            exc_type=type(exc).__name__,
            request_id=req.request_id,
            conversation_id=conversation_id,
            detail_redacted=str(exc)[:300],
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="STORAGE_UNAVAILABLE",
        ) from exc

    final = ChatResponse.model_validate(committed)
    if committed is response_payload and final.perf_summary is not None:
        db_commit_ms = (time.perf_counter() - t_commit_start) * 1000.0
        final.perf_summary.db_commit_ms = round(db_commit_ms, 3)
        final.perf_summary.total_ms = round(final.perf_summary.total_ms + db_commit_ms, 3)
    return final


@router.get("/conversations/{conversation_id}/history", response_model=ConversationHistoryResponse)
def conversation_history(
    conversation_id: str,
    request: Request,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    x_customer_id: str | None = Header(default=None, alias="X-Customer-Id"),
) -> ConversationHistoryResponse:
    customer_id = require_customer_id(x_customer_id)
    _, repo, _, _ = _get_state(request)

    conv = repo.get_conversation(conversation_id)
    if conv is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")
    if conv.customer_id != customer_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Cross-session access denied")

    total, rows = repo.get_messages_paginated(conversation_id, limit=limit, offset=offset)
    items = [
        ChatMessageDTO(
            id=row.id,
            turn_no=row.turn_no,
            role=row.role,
            agent_name=row.agent_name,
            content_redacted=row.content_redacted,
            created_at=row.created_at.isoformat(),
        )
        for row in rows
    ]
    return ConversationHistoryResponse(
        conversation_id=conversation_id,
        total=total,
        limit=limit,
        offset=offset,
        has_more=(offset + len(items)) < total,
        items=items,
    )


@router.get("/conversations/{conversation_id}/trace", response_model=ConversationTraceResponse)
def conversation_trace(
    conversation_id: str,
    request: Request,
    turn_no: int | None = Query(default=None, ge=1),
    x_customer_id: str | None = Header(default=None, alias="X-Customer-Id"),
    x_operator_token: str | None = Header(default=None, alias="X-Operator-Token"),
) -> ConversationTraceResponse:
    settings, repo, _, _ = _get_state(request)

    is_operator = False
    if x_operator_token is not None:
        actor = verify_operator_token(x_operator_token, settings)
        if actor is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid X-Operator-Token",
            )
        is_operator = True
    else:
        customer_id = require_customer_id(x_customer_id)

    conv = repo.get_conversation(conversation_id)
    if conv is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")

    if not is_operator and conv.customer_id != customer_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Cross-session access denied")

    context = ConversationContext.model_validate_json(conv.context_json)
    events = repo.get_events(conversation_id, turn_no=turn_no)
    event_dtos = [
        AgentEventDTO(
            event_id=evt.event_id,
            turn_no=evt.turn_no,
            event_type=evt.event_type,
            agent_name=evt.agent_name,
            content=evt.content,
            metadata_json=json.loads(evt.metadata_json) if evt.metadata_json else {},
            latency_ms=evt.latency_ms,
            created_at=evt.created_at.isoformat(),
        )
        for evt in events
    ]
    return ConversationTraceResponse(
        conversation_id=conversation_id,
        current_agent=conv.current_agent,
        context_slots=context.eight_slots_dict(),
        events=event_dtos,
        perf_summary=next(
            (
                perf
                for evt in reversed(event_dtos)
                if evt.event_type == "message"
                and (perf := _perf_from_metadata(evt.metadata_json)) is not None
            ),
            None,
        ),
        last_created_ticket=context.created_ticket_summary(),
    )


@router.get("/products", response_model=ProductListResponse)
def list_products(
    request: Request,
    q: str | None = Query(default=None, max_length=64),
    category: str | None = Query(default=None, max_length=64),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> ProductListResponse:
    _, repo, _, _ = _get_state(request)
    total, rows = repo.search_products(keyword=q, category=category, limit=limit, offset=offset)
    items = [
        ProductItemDTO(
            sku_id=row.sku_id,
            name=row.name,
            category=row.category,
            price_cents=row.price_cents,
            stock_qty=row.stock_qty,
            stock_status=row.stock_status,
            highlights=row.highlights,
            is_active=row.is_active,
        )
        for row in rows
    ]
    return ProductListResponse(total=total, items=items)


@router.get("/orders/{order_no}", response_model=OrderResponseDTO)
def get_order(
    order_no: str,
    request: Request,
    phone_last4: str | None = Query(default=None),
    x_customer_id: str | None = Header(default=None, alias="X-Customer-Id"),
    x_operator_token: str | None = Header(default=None, alias="X-Operator-Token"),
) -> OrderResponseDTO:
    settings, repo, _, _ = _get_state(request)

    if x_operator_token is not None:
        actor = verify_operator_token(x_operator_token, settings)
        if actor is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid X-Operator-Token",
            )
        order = repo.get_order_by_no(order_no)
        if order is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")
    else:
        customer_id = require_customer_id(x_customer_id)
        if phone_last4 is None or not _PHONE_LAST4_RE.match(phone_last4):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Buyer order lookup requires valid 4-digit phone_last4 query parameter",
            )
        order = repo.get_order_verified(
            order_no=order_no,
            phone_last4=phone_last4,
            customer_id=customer_id,
        )
        if order is None:
            # Uniform 403 prevents order existence enumeration
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="NOT_FOUND_OR_DENIED",
            )

    return OrderResponseDTO(
        order_no=order.order_no,
        customer_name=order.customer_name,
        phone_last4=order.phone_last4,
        status=order.status,
        total_cents=order.total_cents,
        items=json.loads(order.items_json) if order.items_json else [],
        logistics_company=order.logistics_company,
        tracking_no=order.tracking_no,
        logistics_trace=json.loads(order.logistics_trace_json) if order.logistics_trace_json else [],
        created_at=order.created_at.isoformat(),
        delivered_at=order.delivered_at.isoformat() if order.delivered_at else None,
    )


@router.get("/ops/tickets", response_model=OpsTicketListResponse)
def list_ops_tickets(
    request: Request,
    status_filter: TicketStatus | None = Query(default=None, alias="status"),
    ticket_type: TicketType | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    x_operator_token: str | None = Header(default=None, alias="X-Operator-Token"),
) -> OpsTicketListResponse:
    _require_operator(request, x_operator_token)
    _, repo, _, _ = _get_state(request)
    total, rows = repo.list_tickets(
        status=status_filter,
        ticket_type=ticket_type,
        limit=limit,
        offset=offset,
    )
    items = [
        ServiceTicketDTO(
            ticket_no=row.ticket_no,
            conversation_id=row.conversation_id,
            order_no=row.order_no,
            customer_id=row.customer_id,
            ticket_type=row.ticket_type,  # type: ignore[arg-type]
            status=row.status,  # type: ignore[arg-type]
            description=row.description,
            contact_masked=row.contact_masked,
            operator_note=row.operator_note,
            reviewed_by=row.reviewed_by,
            created_at=row.created_at.isoformat(),
            updated_at=row.updated_at.isoformat(),
        )
        for row in rows
    ]
    return OpsTicketListResponse(total=total, items=items)


@router.post("/ops/tickets/{ticket_no}/review", response_model=ServiceTicketDTO)
def review_ops_ticket(
    ticket_no: str,
    req: TicketReviewRequest,
    request: Request,
    x_operator_token: str | None = Header(default=None, alias="X-Operator-Token"),
) -> ServiceTicketDTO:
    reviewed_by = _require_operator(request, x_operator_token)
    settings, repo, _, _ = _get_state(request)

    redacted_note: str | None = None
    if req.operator_note is not None:
        extra_secrets = tuple(s for s in (settings.llm_api_key, settings.operator_token) if s)
        redacted_note, _ = redact_text(req.operator_note.strip(), extra_secrets=extra_secrets)

    payload_sha = compute_payload_sha256(
        {
            "ticket_no": ticket_no.strip().upper(),
            "action": req.action,
            "operator_note": redacted_note,
            "reviewed_by": reviewed_by,
        }
    )

    try:
        ticket, _replayed = repo.review_service_ticket_atomic(
            ticket_no=ticket_no,
            action=req.action,
            operator_note=redacted_note,
            reviewed_by=reviewed_by,
            request_id=req.request_id,
            payload_sha256=payload_sha,
        )
    except TicketNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ticket not found") from exc
    except (TicketStateConflictError, IdempotencyConflictError) as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    return ServiceTicketDTO(
        ticket_no=ticket.ticket_no,
        conversation_id=ticket.conversation_id,
        order_no=ticket.order_no,
        customer_id=ticket.customer_id,
        ticket_type=ticket.ticket_type,  # type: ignore[arg-type]
        status=ticket.status,  # type: ignore[arg-type]
        description=ticket.description,
        contact_masked=ticket.contact_masked,
        operator_note=ticket.operator_note,
        reviewed_by=ticket.reviewed_by,
        created_at=ticket.created_at.isoformat(),
        updated_at=ticket.updated_at.isoformat(),
    )

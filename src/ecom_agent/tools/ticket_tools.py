"""Controlled after-sales ticket tools (create PENDING_REVIEW draft/ticket and query status)."""

from __future__ import annotations

from ecom_agent.db.repository import EcomRepository, PendingTicketDraftData
from ecom_agent.tools.validator import (
    CreateServiceTicketInput,
    CreateServiceTicketOutput,
    PendingTicketDraft,
    QueryTicketStatusInput,
    QueryTicketStatusOutput,
    TicketRecordSummary,
    mask_contact,
)


def execute_create_service_ticket(
    repo: EcomRepository,
    params: CreateServiceTicketInput,
    *,
    customer_id: str,
    conversation_id: str,
    staged_drafts: list[PendingTicketDraft] | None = None,
) -> CreateServiceTicketOutput:
    """Validate ownership and either stage PendingTicketDraft (Phase 2) or commit PENDING_REVIEW."""
    order = repo.get_order_verified(
        order_no=params.order_no,
        phone_last4=params.phone_last4,
        customer_id=customer_id,
    )
    if order is None:
        return CreateServiceTicketOutput(
            created=False,
            order_no=params.order_no,
            ticket_type=params.ticket_type,
            error_code="NOT_FOUND_OR_DENIED",
        )

    contact_masked = mask_contact(params.contact)
    ticket_no = repo.generate_ticket_no()

    if staged_drafts is not None:
        draft = PendingTicketDraft(
            ticket_no=ticket_no,
            order_no=order.order_no,
            phone_last4=params.phone_last4,
            ticket_type=params.ticket_type,
            description=params.description,
            contact_masked=contact_masked,
            status="PENDING_REVIEW",
        )
        staged_drafts.append(draft)
        return CreateServiceTicketOutput(
            created=True,
            ticket_no=ticket_no,
            status="PENDING_REVIEW",
            order_no=order.order_no,
            ticket_type=params.ticket_type,
            contact_masked=contact_masked,
            error_code="NONE",
        )

    ticket = repo.create_service_ticket_atomic(
        draft=PendingTicketDraftData(
            ticket_no=ticket_no,
            order_no=order.order_no,
            phone_last4=params.phone_last4,
            ticket_type=params.ticket_type,
            description=params.description,
            contact_masked=contact_masked,
        ),
        conversation_id=conversation_id,
        customer_id=customer_id,
    )
    return CreateServiceTicketOutput(
        created=True,
        ticket_no=ticket.ticket_no,
        status=ticket.status,  # type: ignore[arg-type]
        order_no=ticket.order_no,
        ticket_type=ticket.ticket_type,  # type: ignore[arg-type]
        contact_masked=ticket.contact_masked,
        error_code="NONE",
    )


def execute_query_ticket_status(
    repo: EcomRepository,
    params: QueryTicketStatusInput,
    *,
    customer_id: str | None = None,
) -> QueryTicketStatusOutput:
    """Query ticket statuses only when phone_last4 ownership check is present and valid."""
    if not params.phone_last4:
        return QueryTicketStatusOutput(
            verified=False,
            tickets=[],
            error_code="MISSING_AUTH",
        )

    if not params.ticket_no and not params.order_no:
        return QueryTicketStatusOutput(
            verified=False,
            tickets=[],
            error_code="NOT_FOUND_OR_DENIED",
        )

    rows = repo.query_tickets_verified(
        phone_last4=params.phone_last4,
        ticket_no=params.ticket_no,
        order_no=params.order_no,
        customer_id=customer_id,
    )
    if not rows:
        return QueryTicketStatusOutput(
            verified=False,
            tickets=[],
            error_code="NOT_FOUND_OR_DENIED",
        )

    summaries = [
        TicketRecordSummary(
            ticket_no=row.ticket_no,
            order_no=row.order_no,
            ticket_type=row.ticket_type,  # type: ignore[arg-type]
            status=row.status,  # type: ignore[arg-type]
            created_at=row.created_at.isoformat(),
            updated_at=row.updated_at.isoformat(),
            operator_note=row.operator_note,
        )
        for row in rows
    ]
    return QueryTicketStatusOutput(verified=True, tickets=summaries, error_code="NONE")

"""Dual-factor ownership-verified read-only order and logistics tools."""

from __future__ import annotations

import json

from ecom_agent.db.repository import EcomRepository
from ecom_agent.tools.validator import (
    GetLogisticsTraceInput,
    GetLogisticsTraceOutput,
    LogisticsNode,
    LookupOrderInput,
    LookupOrderOutput,
    OrderItemInfo,
)


def execute_lookup_order(
    repo: EcomRepository,
    params: LookupOrderInput,
    *,
    customer_id: str | None = None,
) -> LookupOrderOutput:
    """Look up order details only after verifying order_no + phone_last4 (+ customer_id)."""
    order = repo.get_order_verified(
        order_no=params.order_no,
        phone_last4=params.phone_last4,
        customer_id=customer_id,
    )
    if order is None:
        return LookupOrderOutput(
            verified=False,
            order_no=params.order_no,
            error_code="NOT_FOUND_OR_DENIED",
        )

    raw_items = json.loads(order.items_json) if order.items_json else []
    items = [OrderItemInfo.model_validate(item) for item in raw_items]
    return LookupOrderOutput(
        verified=True,
        order_no=order.order_no,
        status=order.status,  # type: ignore[arg-type]
        total_cents=order.total_cents,
        created_at=order.created_at.isoformat(),
        items=items,
        error_code="NONE",
    )


def execute_get_logistics_trace(
    repo: EcomRepository,
    params: GetLogisticsTraceInput,
    *,
    customer_id: str | None = None,
) -> GetLogisticsTraceOutput:
    """Look up logistics carrier, tracking number, and nodes after ownership check."""
    order = repo.get_order_verified(
        order_no=params.order_no,
        phone_last4=params.phone_last4,
        customer_id=customer_id,
    )
    if order is None:
        return GetLogisticsTraceOutput(
            verified=False,
            order_no=params.order_no,
            error_code="NOT_FOUND_OR_DENIED",
        )

    if order.status in {"PENDING_PAY", "PAID", "CANCELLED"} or not order.tracking_no:
        return GetLogisticsTraceOutput(
            verified=True,
            order_no=order.order_no,
            current_status=order.status,
            nodes=[],
            error_code="NOT_SHIPPED",
        )

    raw_nodes = json.loads(order.logistics_trace_json) if order.logistics_trace_json else []
    nodes = [LogisticsNode.model_validate(node) for node in raw_nodes]
    return GetLogisticsTraceOutput(
        verified=True,
        order_no=order.order_no,
        logistics_company=order.logistics_company,
        tracking_no=order.tracking_no,
        current_status=order.status,
        nodes=nodes,
        error_code="NONE",
    )

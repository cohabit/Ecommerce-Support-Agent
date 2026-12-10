"""Idempotent synthetic catalog, order, and demo ticket seeder."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from ecom_agent.db.models import (
    ConversationModel,
    OrderModel,
    ProductModel,
    ServiceTicketModel,
    utc_now,
)
from ecom_agent.db.repository import EcomRepository

REQUIRED_VERTICAL_CATEGORIES = {
    "降噪耳机与音频",
    "机械键盘与鼠标",
    "显示器与桌面扩展",
    "存储与移动电源",
    "智能配件与线材",
}

REQUIRED_ORDER_STATUSES = {
    "PENDING_PAY",
    "PAID",
    "SHIPPED",
    "DELIVERED",
    "REFUNDING",
    "CANCELLED",
}


@dataclass(frozen=True)
class SeedSummary:
    skus_inserted: int
    orders_inserted: int
    conversations_inserted: int
    tickets_inserted: int
    total_skus: int
    total_sku_categories: int
    total_orders: int
    total_order_statuses: int


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value)


def validate_seed_payload(payload: dict[str, Any]) -> None:
    """Validate synthetic store minimums before writing to SQLite."""
    products = payload.get("products", [])
    orders = payload.get("orders", [])

    if len(products) < 30:
        raise ValueError(f"Seed catalog must contain >= 30 SKUs, got {len(products)}")
    categories = {p["category"] for p in products}
    if not REQUIRED_VERTICAL_CATEGORIES.issubset(categories):
        missing = REQUIRED_VERTICAL_CATEGORIES - categories
        raise ValueError(f"Seed catalog missing vertical categories: {sorted(missing)}")

    if len(orders) < 20:
        raise ValueError(f"Seed orders must contain >= 20 orders, got {len(orders)}")
    statuses = {o["status"] for o in orders}
    if not REQUIRED_ORDER_STATUSES.issubset(statuses):
        missing_s = REQUIRED_ORDER_STATUSES - statuses
        raise ValueError(f"Seed orders missing statuses: {sorted(missing_s)}")

    for o in orders:
        if o["status"] in {"SHIPPED", "DELIVERED"} and len(o.get("logistics_trace", [])) < 2:
            raise ValueError(
                f"Order {o['order_no']} with status {o['status']} must have >= 2 logistics trace nodes"
            )


def seed_database(repo: EcomRepository, seed_path: Path) -> SeedSummary:
    """Create schema if absent and idempotently seed synthetic store data."""
    payload = json.loads(seed_path.read_text(encoding="utf-8"))
    validate_seed_payload(payload)
    repo.create_schema()

    skus_inserted = 0
    orders_inserted = 0
    conversations_inserted = 0
    tickets_inserted = 0

    with repo._write_lock:
        with repo._session_factory() as session:
            now = utc_now()

            for item in payload.get("products", []):
                if session.get(ProductModel, item["sku_id"]) is None:
                    session.add(
                        ProductModel(
                            sku_id=item["sku_id"],
                            name=item["name"],
                            category=item["category"],
                            price_cents=int(item["price_cents"]),
                            stock_qty=int(item["stock_qty"]),
                            stock_status=item["stock_status"],
                            specs_json=json.dumps(item.get("specs", {}), ensure_ascii=False),
                            highlights=item.get("highlights", ""),
                            is_active=bool(item.get("is_active", True)),
                            updated_at=now,
                        )
                    )
                    skus_inserted += 1

            for order in payload.get("orders", []):
                if session.get(OrderModel, order["order_no"]) is None:
                    session.add(
                        OrderModel(
                            order_no=order["order_no"],
                            customer_id=order["customer_id"],
                            customer_name=order["customer_name"],
                            phone_last4=order["phone_last4"],
                            status=order["status"],
                            total_cents=int(order["total_cents"]),
                            items_json=json.dumps(order.get("items", []), ensure_ascii=False),
                            logistics_company=order.get("logistics_company"),
                            tracking_no=order.get("tracking_no"),
                            logistics_trace_json=json.dumps(
                                order.get("logistics_trace", []), ensure_ascii=False
                            ),
                            created_at=_parse_dt(order.get("created_at")) or now,
                            delivered_at=_parse_dt(order.get("delivered_at")),
                        )
                    )
                    orders_inserted += 1

            for conv in payload.get("conversations", []):
                if session.get(ConversationModel, conv["conversation_id"]) is None:
                    session.add(
                        ConversationModel(
                            conversation_id=conv["conversation_id"],
                            customer_id=conv["customer_id"],
                            current_agent=conv.get("current_agent", "triage_agent"),
                            context_json=json.dumps(conv.get("context", {}), ensure_ascii=False),
                            followup_turns=int(conv.get("followup_turns", 0)),
                            status=conv.get("status", "ACTIVE"),
                            created_at=now,
                            updated_at=now,
                        )
                    )
                    conversations_inserted += 1

            for ticket in payload.get("service_tickets", []):
                if session.get(ServiceTicketModel, ticket["ticket_no"]) is None:
                    session.add(
                        ServiceTicketModel(
                            ticket_no=ticket["ticket_no"],
                            conversation_id=ticket["conversation_id"],
                            order_no=ticket["order_no"],
                            customer_id=ticket["customer_id"],
                            ticket_type=ticket["ticket_type"],
                            status=ticket["status"],
                            description=ticket["description"],
                            contact_masked=ticket["contact_masked"],
                            operator_note=ticket.get("operator_note"),
                            reviewed_by=ticket.get("reviewed_by"),
                            created_at=now,
                            updated_at=now,
                        )
                    )
                    tickets_inserted += 1

            session.commit()

    stats = repo.get_seed_stats()
    return SeedSummary(
        skus_inserted=skus_inserted,
        orders_inserted=orders_inserted,
        conversations_inserted=conversations_inserted,
        tickets_inserted=tickets_inserted,
        total_skus=stats["seed_skus"],
        total_sku_categories=stats["seed_sku_categories"],
        total_orders=stats["seed_orders"],
        total_order_statuses=stats["seed_order_statuses"],
    )

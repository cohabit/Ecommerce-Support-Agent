"""Single-writer repository with short atomic transactions and dual-factor checks."""

from __future__ import annotations

import json
import secrets
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import Engine, func, select, text
from sqlalchemy.orm import Session, sessionmaker

from ecom_agent.db.models import (
    AgentEventModel,
    Base,
    ChatMessageModel,
    ConversationModel,
    IdempotencyRecordModel,
    OrderModel,
    ProductModel,
    ServiceTicketModel,
    utc_now,
)

ALLOWED_TICKET_TRANSITIONS: dict[str, set[str]] = {
    "PENDING_REVIEW": {"APPROVED", "REJECTED"},
    "APPROVED": {"RESOLVED"},
    "REJECTED": set(),
    "RESOLVED": set(),
}


class TicketStateConflictError(Exception):
    """Raised on invalid or duplicate ticket state transition (HTTP 409)."""


class IdempotencyConflictError(Exception):
    """Raised when request_id is reused with a different payload SHA-256 (HTTP 409)."""


class TicketNotFoundError(Exception):
    """Raised when a requested service ticket does not exist (HTTP 404)."""


@dataclass(frozen=True)
class IdempotencyHit:
    status_code: int
    response: dict[str, Any]


@dataclass(frozen=True)
class PendingTicketDraftData:
    """In-memory ticket draft staged during Phase 2 orchestration before Phase 3 commit."""

    order_no: str
    phone_last4: str
    ticket_type: str
    description: str
    contact_masked: str
    ticket_no: str | None = None


class EcomRepository:
    """Repository enforcing short read-only queries and serialized single-writer commits."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._session_factory = sessionmaker(bind=engine, expire_on_commit=False, future=True)
        self._write_lock = threading.RLock()

    @property
    def engine(self) -> Engine:
        return self._engine

    def create_schema(self) -> None:
        """Create all 7 tables if they do not exist."""
        with self._write_lock:
            Base.metadata.create_all(self._engine)

    def check_storage_writable(self) -> tuple[bool, str | None]:
        """Probe write capability with one short transaction that is always rolled back.

        Returns (writable, error_type). No business row is ever committed.
        """
        with self._write_lock:
            session = self._session_factory()
            try:
                session.add(
                    IdempotencyRecordModel(
                        scope_key="__ready_probe__",
                        request_id=f"__ready_probe_{uuid4().hex}",
                        payload_sha256="0" * 64,
                        response_json="{}",
                        status_code=200,
                        created_at=utc_now(),
                    )
                )
                session.flush()
                return True, None
            except Exception as exc:  # noqa: BLE001 - classify any storage failure
                return False, type(exc).__name__
            finally:
                session.rollback()
                session.close()

    def check_ready(self) -> dict[str, Any]:
        """Verify SQLite connectivity, WAL journal mode, and rollback-only write capability."""
        with self._session_factory() as session:
            session.execute(text("SELECT 1"))
            wal_mode = str(session.execute(text("PRAGMA journal_mode;")).scalar() or "").lower()
        writable, error_type = self.check_storage_writable()
        return {
            "db_ok": True,
            "wal_mode": wal_mode,
            "storage_writable": writable,
            "storage_error": error_type,
        }

    def get_seed_stats(self) -> dict[str, Any]:
        """Return counts and category/status coverage for catalog and order seed data."""
        with self._session_factory() as session:
            sku_count = session.scalar(select(func.count()).select_from(ProductModel)) or 0
            sku_categories = list(
                session.scalars(select(ProductModel.category).distinct()).all()
            )
            order_count = session.scalar(select(func.count()).select_from(OrderModel)) or 0
            order_statuses = list(
                session.scalars(select(OrderModel.status).distinct()).all()
            )
            ticket_count = session.scalar(select(func.count()).select_from(ServiceTicketModel)) or 0
        return {
            "seed_skus": int(sku_count),
            "seed_sku_categories": len(sku_categories),
            "sku_categories": sorted(sku_categories),
            "seed_orders": int(order_count),
            "seed_order_statuses": len(order_statuses),
            "order_statuses": sorted(order_statuses),
            "seed_tickets": int(ticket_count),
        }

    # ------------------------------------------------------------------
    # Read-only queries (never acquire _write_lock)
    # ------------------------------------------------------------------

    def search_products(
        self,
        *,
        keyword: str | None = None,
        category: str | None = None,
        max_price_cents: int | None = None,
        limit: int = 5,
        offset: int = 0,
    ) -> tuple[int, list[ProductModel]]:
        with self._session_factory() as session:
            stmt = select(ProductModel).where(ProductModel.is_active.is_(True))
            if category:
                stmt = stmt.where(ProductModel.category == category)
            if max_price_cents is not None:
                stmt = stmt.where(ProductModel.price_cents <= max_price_cents)
            rows = list(session.scalars(stmt.order_by(ProductModel.sku_id.asc())).all())
            known_categories = {
                str(c).lower() for c in session.scalars(select(ProductModel.category).distinct()).all()
            }

        if keyword:
            rows = self._rank_products(
                rows,
                keyword=keyword,
                explicit_category=bool(category),
                known_categories=known_categories,
            )

        total = len(rows)
        return total, rows[offset : offset + limit]

    @staticmethod
    def _violates_product_type(kw: str, name: str) -> bool:
        """Return True when an explicit product-type word in the query contradicts the SKU name."""
        plain_line_name = name.replace("无线", "").replace("有线", "")
        if "耳机" in kw and "收纳包" not in kw and "耳放" not in kw:
            if "耳机" not in name or "收纳包" in name:
                return True
        for word in ("麦克风", "音箱", "耳放", "鼠标垫", "接收器", "收纳包", "扩展坞", "挂灯", "读卡器"):
            if word in kw and word not in name:
                return True
        if "键盘" in kw and "鼠标垫" not in kw and "轴体" not in kw and "键盘" not in name:
            return True
        if "鼠标" in kw and "鼠标垫" not in kw and "接收器" not in kw:
            if "鼠标" not in name or "鼠标垫" in name or "接收器" in name:
                return True
        if "显示器" in kw and not any(w in kw for w in ("支架", "挂灯", "视频线", "高清线")):
            if not ("显示器" in name or "电竞屏" in name):
                return True
            if any(w in name for w in ("支架", "挂灯", "视频线", "高清线")):
                return True
        if "支架" in kw and "支架" not in name:
            return True
        if any(w in kw for w in ("硬盘", "固态")) and not ("硬盘" in name or "pssd" in name):
            return True
        if any(w in kw for w in ("移动电源", "充电宝")) and not ("移动电源" in name or "充电宝" in name):
            return True
        if any(w in kw for w in ("充电头", "氮化镓")) and not ("充电头" in name or "氮化镓" in name):
            return True
        if (
            any(w in kw for w in ("数据线", "雷电", "视频线", "高清线"))
            and "扩展坞" not in kw
            and "pssd" not in kw
            and "线" not in plain_line_name
        ):
            return True
        return False

    @classmethod
    def _rank_products(
        cls,
        rows: list[ProductModel],
        *,
        keyword: str,
        explicit_category: bool,
        known_categories: set[str],
    ) -> list[ProductModel]:
        """Field-weighted relevance: name > highlights/specs > category (category only if explicit)."""
        kw = keyword.strip().lower()
        tokens = [tok for tok in kw.split() if tok]
        cleaned_cat_kw = kw.replace("类目", "").replace("分类", "").strip()
        is_category_query = (
            explicit_category
            or "类目" in kw
            or "分类" in kw
            or kw in known_categories
            or cleaned_cat_kw in known_categories
        )
        grams = [kw[i : i + 2] for i in range(len(kw) - 1) if kw[i : i + 2].strip() == kw[i : i + 2]]

        scored: list[tuple[int, bool, ProductModel]] = []
        for prod in rows:
            name_text = f"{prod.sku_id} {prod.name}".lower()
            detail_text = f"{prod.highlights} {prod.specs_json}".lower()
            cat_text = prod.category.lower()

            if not is_category_query and cls._violates_product_type(kw, prod.name.lower()):
                continue

            score = 0
            if kw in name_text:
                score += 100
            score += 40 * sum(1 for tok in tokens if tok in name_text)
            score += 20 * sum(1 for g in grams if g in name_text)
            if kw in detail_text:
                score += 30
            score += 12 * sum(1 for tok in tokens if tok in detail_text)
            score += 5 * sum(1 for g in grams if g in detail_text)
            if is_category_query and cleaned_cat_kw and (
                cleaned_cat_kw in cat_text or cat_text in cleaned_cat_kw
            ):
                score += 25
            if score > 0:
                scored.append((score, prod.stock_qty > 0, prod))

        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return [item[2] for item in scored]

    def get_product_detail(self, sku_id: str) -> ProductModel | None:
        with self._session_factory() as session:
            return session.get(ProductModel, sku_id.strip().upper())

    def get_order_by_no(self, order_no: str) -> OrderModel | None:
        """Unfiltered order lookup reserved strictly for operator bypass."""
        with self._session_factory() as session:
            return session.get(OrderModel, order_no.strip().upper())

    def get_order_verified(
        self,
        *,
        order_no: str,
        phone_last4: str,
        customer_id: str | None = None,
    ) -> OrderModel | None:
        """Verify dual-factor ownership (phone_last4 + optional customer_id) before returning order."""
        normalized_order = order_no.strip().upper()
        with self._session_factory() as session:
            order = session.get(OrderModel, normalized_order)
            if order is None:
                return None
            if order.phone_last4 != phone_last4:
                return None
            if customer_id is not None and order.customer_id != customer_id:
                return None
            return order

    def query_tickets_verified(
        self,
        *,
        phone_last4: str,
        ticket_no: str | None = None,
        order_no: str | None = None,
        customer_id: str | None = None,
    ) -> list[ServiceTicketModel]:
        """Return tickets only when associated order passes phone_last4 (+ customer_id) check."""
        with self._session_factory() as session:
            stmt = (
                select(ServiceTicketModel)
                .join(OrderModel, ServiceTicketModel.order_no == OrderModel.order_no)
                .where(OrderModel.phone_last4 == phone_last4)
            )
            if customer_id is not None:
                stmt = stmt.where(OrderModel.customer_id == customer_id)
            if ticket_no:
                stmt = stmt.where(ServiceTicketModel.ticket_no == ticket_no.strip().upper())
            if order_no:
                stmt = stmt.where(ServiceTicketModel.order_no == order_no.strip().upper())
            stmt = stmt.order_by(ServiceTicketModel.created_at.desc())
            return list(session.scalars(stmt).all())

    def list_tickets(
        self,
        *,
        status: str | None = None,
        ticket_type: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[int, list[ServiceTicketModel]]:
        with self._session_factory() as session:
            stmt = select(ServiceTicketModel)
            count_stmt = select(func.count()).select_from(ServiceTicketModel)
            if status:
                stmt = stmt.where(ServiceTicketModel.status == status)
                count_stmt = count_stmt.where(ServiceTicketModel.status == status)
            if ticket_type:
                stmt = stmt.where(ServiceTicketModel.ticket_type == ticket_type)
                count_stmt = count_stmt.where(ServiceTicketModel.ticket_type == ticket_type)
            total = int(session.scalar(count_stmt) or 0)
            rows = list(
                session.scalars(
                    stmt.order_by(ServiceTicketModel.updated_at.desc(), ServiceTicketModel.ticket_no.desc())
                    .offset(offset)
                    .limit(limit)
                ).all()
            )
            return total, rows

    def get_ticket(self, ticket_no: str) -> ServiceTicketModel | None:
        with self._session_factory() as session:
            return session.get(ServiceTicketModel, ticket_no.strip().upper())

    def get_conversation(self, conversation_id: str) -> ConversationModel | None:
        with self._session_factory() as session:
            return session.get(ConversationModel, conversation_id)

    def get_messages_paginated(
        self,
        conversation_id: str,
        *,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[int, list[ChatMessageModel]]:
        with self._session_factory() as session:
            total = int(
                session.scalar(
                    select(func.count())
                    .select_from(ChatMessageModel)
                    .where(ChatMessageModel.conversation_id == conversation_id)
                )
                or 0
            )
            rows = list(
                session.scalars(
                    select(ChatMessageModel)
                    .where(ChatMessageModel.conversation_id == conversation_id)
                    .order_by(ChatMessageModel.turn_no.asc(), ChatMessageModel.id.asc())
                    .offset(offset)
                    .limit(limit)
                ).all()
            )
            return total, rows

    def get_recent_messages(self, conversation_id: str, *, limit: int = 20) -> list[ChatMessageModel]:
        with self._session_factory() as session:
            rows = list(
                session.scalars(
                    select(ChatMessageModel)
                    .where(ChatMessageModel.conversation_id == conversation_id)
                    .order_by(ChatMessageModel.turn_no.desc(), ChatMessageModel.id.desc())
                    .limit(limit)
                ).all()
            )
        rows.reverse()
        return rows

    def get_events(
        self,
        conversation_id: str,
        *,
        turn_no: int | None = None,
    ) -> list[AgentEventModel]:
        with self._session_factory() as session:
            stmt = select(AgentEventModel).where(AgentEventModel.conversation_id == conversation_id)
            if turn_no is not None:
                stmt = stmt.where(AgentEventModel.turn_no == turn_no)
            stmt = stmt.order_by(AgentEventModel.turn_no.asc(), AgentEventModel.created_at.asc())
            return list(session.scalars(stmt).all())

    def check_idempotency(
        self,
        *,
        scope_key: str,
        request_id: str,
        payload_sha256: str,
    ) -> IdempotencyHit | None:
        """Read-only Phase 1 idempotency check."""
        with self._session_factory() as session:
            rec = session.scalar(
                select(IdempotencyRecordModel).where(
                    IdempotencyRecordModel.scope_key == scope_key,
                    IdempotencyRecordModel.request_id == request_id,
                )
            )
            if rec is None:
                return None
            if rec.payload_sha256 != payload_sha256:
                raise IdempotencyConflictError(
                    f"request_id '{request_id}' reused with a different payload under scope '{scope_key}'"
                )
            return IdempotencyHit(
                status_code=rec.status_code,
                response=json.loads(rec.response_json),
            )

    # ------------------------------------------------------------------
    # Serialized short atomic write transactions (_write_lock)
    # ------------------------------------------------------------------

    @staticmethod
    def generate_ticket_no() -> str:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
        suffix = f"{secrets.randbelow(1_000_000):06d}"
        return f"TKT{stamp}{suffix}"

    def _check_idempotency_in_tx(
        self,
        session: Session,
        *,
        scope_key: str,
        request_id: str,
        payload_sha256: str,
    ) -> IdempotencyHit | None:
        rec = session.scalar(
            select(IdempotencyRecordModel).where(
                IdempotencyRecordModel.scope_key == scope_key,
                IdempotencyRecordModel.request_id == request_id,
            )
        )
        if rec is None:
            return None
        if rec.payload_sha256 != payload_sha256:
            raise IdempotencyConflictError(
                f"request_id '{request_id}' reused with a different payload under scope '{scope_key}'"
            )
        return IdempotencyHit(status_code=rec.status_code, response=json.loads(rec.response_json))

    def create_service_ticket_atomic(
        self,
        *,
        draft: PendingTicketDraftData,
        conversation_id: str,
        customer_id: str,
    ) -> ServiceTicketModel:
        """Standalone atomic ticket creation helper (always PENDING_REVIEW)."""
        with self._write_lock:
            with self._session_factory() as session:
                order = session.get(OrderModel, draft.order_no.strip().upper())
                if order is None or order.phone_last4 != draft.phone_last4 or order.customer_id != customer_id:
                    raise PermissionError("NOT_FOUND_OR_DENIED")
                conv = session.get(ConversationModel, conversation_id)
                if conv is None:
                    now = utc_now()
                    conv = ConversationModel(
                        conversation_id=conversation_id,
                        customer_id=customer_id,
                        current_agent="after_sales_agent",
                        context_json="{}",
                        followup_turns=0,
                        status="ACTIVE",
                        created_at=now,
                        updated_at=now,
                    )
                    session.add(conv)
                now = utc_now()
                ticket = ServiceTicketModel(
                    ticket_no=draft.ticket_no or self.generate_ticket_no(),
                    conversation_id=conversation_id,
                    order_no=order.order_no,
                    customer_id=customer_id,
                    ticket_type=draft.ticket_type,
                    status="PENDING_REVIEW",
                    description=draft.description,
                    contact_masked=draft.contact_masked,
                    operator_note=None,
                    reviewed_by=None,
                    created_at=now,
                    updated_at=now,
                )
                session.add(ticket)
                session.commit()
                session.refresh(ticket)
                return ticket

    def review_service_ticket_atomic(
        self,
        *,
        ticket_no: str,
        action: str,
        operator_note: str | None,
        reviewed_by: str,
        request_id: str,
        payload_sha256: str,
    ) -> tuple[ServiceTicketModel, bool]:
        """Atomically transition ticket status, append ops_review event, and save idempotency record.

        Returns (ticket_model, replayed_from_idempotency).
        """
        normalized_ticket = ticket_no.strip().upper()
        scope_key = f"ticket_review:{normalized_ticket}"

        with self._write_lock:
            with self._session_factory() as session:
                hit = self._check_idempotency_in_tx(
                    session,
                    scope_key=scope_key,
                    request_id=request_id,
                    payload_sha256=payload_sha256,
                )
                if hit is not None:
                    existing = session.get(ServiceTicketModel, normalized_ticket)
                    if existing is None:
                        raise TicketNotFoundError(normalized_ticket)
                    return existing, True

                ticket = session.get(ServiceTicketModel, normalized_ticket)
                if ticket is None:
                    raise TicketNotFoundError(normalized_ticket)

                from_status = ticket.status
                allowed_targets = ALLOWED_TICKET_TRANSITIONS.get(from_status, set())
                if action not in allowed_targets:
                    raise TicketStateConflictError(
                        f"Invalid ticket transition: {from_status} -> {action}"
                    )

                now = utc_now()
                ticket.status = action
                if operator_note is not None:
                    ticket.operator_note = operator_note
                ticket.reviewed_by = reviewed_by
                ticket.updated_at = now

                max_turn = int(
                    session.scalar(
                        select(func.max(AgentEventModel.turn_no)).where(
                            AgentEventModel.conversation_id == ticket.conversation_id
                        )
                    )
                    or 0
                )
                review_event = AgentEventModel(
                    event_id=f"evt_{uuid4().hex}",
                    conversation_id=ticket.conversation_id,
                    turn_no=max_turn + 1,
                    event_type="ops_review",
                    agent_name="ops_reviewer",
                    content=f"工单 {ticket.ticket_no} 状态变更: {from_status} -> {action}",
                    metadata_json=json.dumps(
                        {
                            "ticket_no": ticket.ticket_no,
                            "from_status": from_status,
                            "to_status": action,
                            "reviewed_by": reviewed_by,
                            "operator_note_redacted": operator_note or "",
                        },
                        ensure_ascii=False,
                    ),
                    latency_ms=0,
                    created_at=now,
                )
                session.add(review_event)

                snapshot = {
                    "ticket_no": ticket.ticket_no,
                    "conversation_id": ticket.conversation_id,
                    "order_no": ticket.order_no,
                    "customer_id": ticket.customer_id,
                    "ticket_type": ticket.ticket_type,
                    "status": ticket.status,
                    "description": ticket.description,
                    "contact_masked": ticket.contact_masked,
                    "operator_note": ticket.operator_note,
                    "reviewed_by": ticket.reviewed_by,
                    "created_at": ticket.created_at.isoformat(),
                    "updated_at": ticket.updated_at.isoformat(),
                }
                idem = IdempotencyRecordModel(
                    scope_key=scope_key,
                    request_id=request_id,
                    payload_sha256=payload_sha256,
                    response_json=json.dumps(snapshot, ensure_ascii=False),
                    status_code=200,
                    created_at=now,
                )
                session.add(idem)
                session.commit()
                session.refresh(ticket)
                return ticket, False

    def commit_chat_turn_atomic(
        self,
        *,
        conversation_id: str,
        customer_id: str,
        current_agent: str,
        context_json: str,
        followup_turns: int,
        turn_no: int,
        user_message_redacted: str,
        assistant_message_redacted: str,
        events: list[dict[str, Any]],
        pending_tickets: list[PendingTicketDraftData],
        scope_key: str,
        request_id: str,
        payload_sha256: str,
        response_payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Phase 3 single short atomic commit for conversation, messages, events, tickets, and idempotency."""
        with self._write_lock:
            with self._session_factory() as session:
                hit = self._check_idempotency_in_tx(
                    session,
                    scope_key=scope_key,
                    request_id=request_id,
                    payload_sha256=payload_sha256,
                )
                if hit is not None:
                    return hit.response

                now = utc_now()
                conv = session.get(ConversationModel, conversation_id)
                if conv is None:
                    conv = ConversationModel(
                        conversation_id=conversation_id,
                        customer_id=customer_id,
                        current_agent=current_agent,
                        context_json=context_json,
                        followup_turns=followup_turns,
                        status="ACTIVE",
                        created_at=now,
                        updated_at=now,
                    )
                    session.add(conv)
                    session.flush()
                else:
                    conv.current_agent = current_agent
                    conv.context_json = context_json
                    conv.followup_turns = followup_turns
                    conv.updated_at = now

                session.add(
                    ChatMessageModel(
                        conversation_id=conversation_id,
                        turn_no=turn_no,
                        role="user",
                        agent_name=None,
                        content_redacted=user_message_redacted,
                        created_at=now,
                    )
                )
                session.add(
                    ChatMessageModel(
                        conversation_id=conversation_id,
                        turn_no=turn_no,
                        role="assistant",
                        agent_name=current_agent,
                        content_redacted=assistant_message_redacted,
                        created_at=now,
                    )
                )

                for evt_idx, evt in enumerate(events):
                    session.add(
                        AgentEventModel(
                            event_id=evt.get("event_id") or f"evt_{uuid4().hex}",
                            conversation_id=conversation_id,
                            turn_no=turn_no,
                            event_type=evt["event_type"],
                            agent_name=evt["agent_name"],
                            content=evt.get("content", ""),
                            metadata_json=json.dumps(evt.get("metadata", {}), ensure_ascii=False),
                            latency_ms=int(evt.get("latency_ms", 0)),
                            created_at=now + timedelta(microseconds=evt_idx),
                        )
                    )

                for draft in pending_tickets:
                    ticket_no = draft.ticket_no or self.generate_ticket_no()
                    session.add(
                        ServiceTicketModel(
                            ticket_no=ticket_no,
                            conversation_id=conversation_id,
                            order_no=draft.order_no,
                            customer_id=customer_id,
                            ticket_type=draft.ticket_type,
                            status="PENDING_REVIEW",
                            description=draft.description,
                            contact_masked=draft.contact_masked,
                            operator_note=None,
                            reviewed_by=None,
                            created_at=now,
                            updated_at=now,
                        )
                    )

                session.add(
                    IdempotencyRecordModel(
                        scope_key=scope_key,
                        request_id=request_id,
                        payload_sha256=payload_sha256,
                        response_json=json.dumps(response_payload, ensure_ascii=False),
                        status_code=200,
                        created_at=now,
                    )
                )
                session.commit()
                return response_payload

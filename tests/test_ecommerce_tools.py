"""M1 tests for SQLite WAL persistence, 7 whitelisted tools, validator branches, and ops review."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from ecom_agent.config import AppSettings
from ecom_agent.db import (
    EcomRepository,
    IdempotencyConflictError,
    TicketNotFoundError,
    TicketStateConflictError,
    create_sqlite_engine,
    seed_database,
)
from ecom_agent.knowledge import PolicyFaqRetriever, load_policy_faq
from ecom_agent.tools import (
    WHITELISTED_TOOL_NAMES,
    CreateServiceTicketOutput,
    GetLogisticsTraceOutput,
    GetProductDetailInput,
    LookupOrderOutput,
    PendingTicketDraft,
    ProductDetailOutput,
    QueryTicketStatusOutput,
    SearchProductsOutput,
    ToolContext,
    ToolPermissionError,
    ToolValidationError,
    UnregisteredToolError,
    build_default_tool_registry,
    mask_contact,
    validate_contact,
)
from ecom_agent.tools.registry import RegisteredTool, ToolRegistry


@pytest.fixture()
def seeded_env(tmp_path: Path):
    settings = AppSettings()
    db_file = tmp_path / "test_ecom.db"
    engine = create_sqlite_engine(f"sqlite:///{db_file.as_posix()}")
    repo = EcomRepository(engine)
    summary = seed_database(repo, settings.seed_catalog_orders_path)
    docs = load_policy_faq(settings.policy_faq_path)
    retriever = PolicyFaqRetriever(docs)
    registry = build_default_tool_registry(repo, retriever)
    return repo, registry, summary, settings


def test_app_settings_bounds():
    default = AppSettings()
    assert default.llm_mode == "offline"
    assert default.llm_timeout_seconds <= 15.0
    assert default.llm_max_retries <= 2

    with pytest.raises(ValidationError):
        AppSettings(llm_timeout_seconds=16.0)

    with pytest.raises(ValidationError):
        AppSettings(llm_max_retries=3)


def test_production_mode_rejects_weak_or_default_operator_token_and_compose_binds_localhost():
    from ecom_agent.config import get_project_root

    with pytest.raises(ValidationError):
        AppSettings(app_env="production")

    with pytest.raises(ValidationError):
        AppSettings(app_env="production", operator_token="change-me-in-production")

    with pytest.raises(ValidationError):
        AppSettings(app_env="production", operator_token="short-1234")

    strong = AppSettings(app_env="production", operator_token="prod-ops-token-9f8e7d6c5b4a3210")
    assert strong.app_env == "production"

    compose_text = (get_project_root() / "docker-compose.yml").read_text(encoding="utf-8")
    assert '"127.0.0.1:8000:8000"' in compose_text
    assert '"127.0.0.1:8501:8501"' in compose_text
    assert "change-me-in-production" not in compose_text


def test_seed_catalog_30_skus_5_categories_and_20_orders_6_statuses(seeded_env):
    repo, _registry, summary, settings = seeded_env
    ready = repo.check_ready()
    assert ready["db_ok"] is True
    assert ready["wal_mode"] == "wal"

    assert summary.total_skus >= 30
    assert summary.total_sku_categories == 5
    assert summary.total_orders >= 20
    assert summary.total_order_statuses == 6

    stats = repo.get_seed_stats()
    assert set(stats["sku_categories"]) == {
        "降噪耳机与音频",
        "机械键盘与鼠标",
        "显示器与桌面扩展",
        "存储与移动电源",
        "智能配件与线材",
    }
    assert set(stats["order_statuses"]) == {
        "PENDING_PAY",
        "PAID",
        "SHIPPED",
        "DELIVERED",
        "REFUNDING",
        "CANCELLED",
    }

    # Re-running seed must be idempotent
    second = seed_database(repo, settings.seed_catalog_orders_path)
    assert second.skus_inserted == 0
    assert second.orders_inserted == 0


def test_seven_registered_tools_schema_and_unregistered_rejection(seeded_env):
    _repo, registry, _summary, _settings = seeded_env
    assert set(registry.tool_names) == WHITELISTED_TOOL_NAMES
    assert len(registry.tool_names) == 7

    ctx = ToolContext(customer_id="cust_001", conversation_id="conv_seed_001")

    with pytest.raises(UnregisteredToolError):
        registry.execute(
            agent_name="after_sales_agent",
            tool_name="refund_order",
            raw_args={"order_no": "ORD20261101002"},
            ctx=ctx,
        )

    with pytest.raises(UnregisteredToolError):
        registry.register(
            RegisteredTool(
                name="update_stock",
                input_model=GetProductDetailInput,
                output_model=ProductDetailOutput,
                handler=lambda p, c: ProductDetailOutput(found=False, sku_id="SKU-AUD-001"),
            )
        )

    # ACL blocks cross-agent tool invocation and unknown agents
    with pytest.raises(ToolPermissionError):
        registry.execute(
            agent_name="product_agent",
            tool_name="lookup_order",
            raw_args={"order_no": "ORD20261101001", "phone_last4": "4321"},
            ctx=ctx,
        )

    with pytest.raises(ToolPermissionError):
        registry.execute(
            agent_name="unknown_agent",
            tool_name="search_products",
            raw_args={"keyword": "耳机"},
            ctx=ctx,
        )

    # Empty registry for whitelisted tool raises KeyError
    empty_reg = ToolRegistry()
    with pytest.raises(KeyError):
        empty_reg.execute(
            agent_name="product_agent",
            tool_name="search_products",
            raw_args={"keyword": "耳机"},
            ctx=ctx,
        )

    # Invalid Pydantic inputs raise ToolValidationError
    with pytest.raises(ToolValidationError):
        registry.execute(
            agent_name="order_logistics_agent",
            tool_name="lookup_order",
            raw_args={"order_no": "BAD_ORDER", "phone_last4": "12"},
            ctx=ctx,
        )

    with pytest.raises(ToolValidationError):
        registry.execute(
            agent_name="product_agent",
            tool_name="get_product_detail",
            raw_args={"sku_id": 12345},
            ctx=ctx,
        )

    # Cover non-string input branches on order_no and query_ticket_status IDs
    for bad_tool, bad_args in (
        ("lookup_order", {"order_no": 12345, "phone_last4": "4321"}),
        ("get_logistics_trace", {"order_no": 12345, "phone_last4": "4321"}),
        (
            "create_service_ticket",
            {
                "order_no": 12345,
                "phone_last4": "4321",
                "ticket_type": "RETURN",
                "description": "正常退货说明描述",
                "contact": "13812345678",
            },
        ),
        ("query_ticket_status", {"ticket_no": 12345, "phone_last4": "4321"}),
    ):
        agent = "order_logistics_agent" if bad_tool in {"lookup_order", "get_logistics_trace"} else "after_sales_agent"
        with pytest.raises(ToolValidationError):
            registry.execute(agent_name=agent, tool_name=bad_tool, raw_args=bad_args, ctx=ctx)

    # Empty string ticket_no normalizes to None and returns NOT_FOUND_OR_DENIED
    empty_q = registry.execute(
        agent_name="after_sales_agent",
        tool_name="query_ticket_status",
        raw_args={"ticket_no": "   ", "phone_last4": "4321"},
        ctx=ctx,
    )
    assert isinstance(empty_q, QueryTicketStatusOutput)
    assert empty_q.error_code == "NOT_FOUND_OR_DENIED"


def test_contact_validator_and_masking_branches():
    assert validate_contact(" 13812345678 ") == "13812345678"
    assert mask_contact("13812345678") == "138****5678"
    assert mask_contact("buyer99@example.com") == "b***@example.com"

    # Reject WeChat IDs or malformed strings
    for bad in ("wechat_123456", "vx:abc", "12345", "bad@"):
        with pytest.raises(ValueError):
            validate_contact(bad)


def test_product_tools_integer_cents_and_stock_status(seeded_env):
    _repo, registry, _summary, _settings = seeded_env
    ctx = ToolContext(customer_id="cust_001", conversation_id="conv_seed_001")

    res = registry.execute(
        agent_name="product_agent",
        tool_name="search_products",
        raw_args={"keyword": "降噪耳机", "max_price_cents": 50000, "limit": 5},
        ctx=ctx,
    )
    assert isinstance(res, SearchProductsOutput)
    assert res.total_matched >= 2
    assert all(isinstance(item.price_cents, int) for item in res.items)
    assert all(item.price_cents <= 50000 for item in res.items)

    # Category filter + zero stock item detail
    detail = registry.execute(
        agent_name="product_agent",
        tool_name="get_product_detail",
        raw_args={"sku_id": " sku-aud-006 "},
        ctx=ctx,
    )
    assert isinstance(detail, ProductDetailOutput)
    assert detail.found is True
    assert detail.stock_qty == 0
    assert detail.price_cents == 39900

    missing = registry.execute(
        agent_name="product_agent",
        tool_name="get_product_detail",
        raw_args={"sku_id": "SKU-NONE-999"},
        ctx=ctx,
    )
    assert isinstance(missing, ProductDetailOutput)
    assert missing.found is False


def test_order_ownership_enforcement_zero_leak(seeded_env):
    _repo, registry, _summary, _settings = seeded_env
    ctx_a = ToolContext(customer_id="cust_001", conversation_id="conv_seed_001")
    ctx_b = ToolContext(customer_id="cust_002", conversation_id="conv_other")

    ok_order = registry.execute(
        agent_name="order_logistics_agent",
        tool_name="lookup_order",
        raw_args={"order_no": " ord20261101001 ", "phone_last4": "4321"},
        ctx=ctx_a,
    )
    assert isinstance(ok_order, LookupOrderOutput)
    assert ok_order.verified is True
    assert ok_order.status == "SHIPPED"
    assert ok_order.total_cents == 49900

    ok_trace = registry.execute(
        agent_name="order_logistics_agent",
        tool_name="get_logistics_trace",
        raw_args={"order_no": "ORD20261101001", "phone_last4": "4321"},
        ctx=ctx_a,
    )
    assert isinstance(ok_trace, GetLogisticsTraceOutput)
    assert ok_trace.verified is True
    assert ok_trace.logistics_company == "顺丰速运"
    assert len(ok_trace.nodes) >= 2

    # Unshipped order returns NOT_SHIPPED
    unshipped = registry.execute(
        agent_name="order_logistics_agent",
        tool_name="get_logistics_trace",
        raw_args={"order_no": "ORD20261101003", "phone_last4": "4321"},
        ctx=ctx_a,
    )
    assert isinstance(unshipped, GetLogisticsTraceOutput)
    assert unshipped.error_code == "NOT_SHIPPED"

    # Wrong phone_last4 returns NOT_FOUND_OR_DENIED with zero leaked fields
    wrong_phone = registry.execute(
        agent_name="order_logistics_agent",
        tool_name="lookup_order",
        raw_args={"order_no": "ORD20261101001", "phone_last4": "9999"},
        ctx=ctx_a,
    )
    assert isinstance(wrong_phone, LookupOrderOutput)
    assert wrong_phone.verified is False
    assert wrong_phone.error_code == "NOT_FOUND_OR_DENIED"
    assert wrong_phone.total_cents is None
    assert wrong_phone.items == []

    # Cross-customer access with even right phone_last4 is denied
    cross_cust = registry.execute(
        agent_name="order_logistics_agent",
        tool_name="get_logistics_trace",
        raw_args={"order_no": "ORD20261101001", "phone_last4": "4321"},
        ctx=ctx_b,
    )
    assert isinstance(cross_cust, GetLogisticsTraceOutput)
    assert cross_cust.verified is False
    assert cross_cust.error_code == "NOT_FOUND_OR_DENIED"
    assert cross_cust.tracking_no is None


def test_after_sales_creates_pending_review_without_auto_refund_or_stock_change(seeded_env):
    repo, registry, _summary, _settings = seeded_env

    # Snapshot order status & SKU stock before ticket creation
    order_before = repo.get_order_by_no("ORD20261101002")
    prod_before = repo.get_product_detail("SKU-KBD-001")
    assert order_before is not None and prod_before is not None

    # Phase 2 staged draft mode does NOT lock or mutate DB yet
    staged: list[PendingTicketDraft] = []
    ctx = ToolContext(
        customer_id="cust_001",
        conversation_id="conv_seed_001",
        staged_tickets=staged,
    )

    with pytest.raises(ToolValidationError):
        registry.execute(
            agent_name="after_sales_agent",
            tool_name="create_service_ticket",
            raw_args={
                "order_no": "ORD20261101002",
                "phone_last4": "4321",
                "ticket_type": "RETURN",
                "description": "   ",
                "contact": "13812345678",
            },
            ctx=ctx,
        )

    with pytest.raises(ToolValidationError):
        registry.execute(
            agent_name="after_sales_agent",
            tool_name="create_service_ticket",
            raw_args={
                "order_no": "ORD20261101002",
                "phone_last4": "4321",
                "ticket_type": "RETURN",
                "description": "  a  ",
                "contact": "13812345678",
            },
            ctx=ctx,
        )

    with pytest.raises(ToolValidationError):
        registry.execute(
            agent_name="after_sales_agent",
            tool_name="create_service_ticket",
            raw_args={
                "order_no": "ORD20261101002",
                "phone_last4": "4321",
                "ticket_type": "RETURN",
                "description": "键盘轻微划痕申请退货",
                "contact": "wx_my_wechat_id",
            },
            ctx=ctx,
        )

    res = registry.execute(
        agent_name="after_sales_agent",
        tool_name="create_service_ticket",
        raw_args={
            "order_no": "ORD20261101002",
            "phone_last4": "4321",
            "ticket_type": "RETURN",
            "description": "收到键盘边角有轻微划痕，申请退货审核",
            "contact": "13812345678",
        },
        ctx=ctx,
    )
    assert isinstance(res, CreateServiceTicketOutput)
    assert res.created is True
    assert res.status == "PENDING_REVIEW"
    assert res.contact_masked == "138****5678"
    assert len(staged) == 1

    # Direct atomic commit mode (without staged_tickets list)
    direct_ctx = ToolContext(
        customer_id="cust_001",
        conversation_id="conv_seed_001",
        staged_tickets=None,
    )
    committed = registry.execute(
        agent_name="after_sales_agent",
        tool_name="create_service_ticket",
        raw_args={
            "order_no": "ORD20261101002",
            "phone_last4": "4321",
            "ticket_type": "RETURN",
            "description": "确认申请退货，待运营人工审核",
            "contact": "buyer99@example.com",
        },
        ctx=direct_ctx,
    )
    assert isinstance(committed, CreateServiceTicketOutput)
    assert committed.created is True
    assert committed.status == "PENDING_REVIEW"
    assert committed.contact_masked == "b***@example.com"

    # Order status & SKU stock must remain 100% unchanged
    order_after = repo.get_order_by_no("ORD20261101002")
    prod_after = repo.get_product_detail("SKU-KBD-001")
    assert order_after is not None and prod_after is not None
    assert order_after.status == order_before.status
    assert prod_after.stock_qty == prod_before.stock_qty

    # Query ticket status checks MISSING_AUTH when phone_last4 is omitted
    missing_auth = registry.execute(
        agent_name="after_sales_agent",
        tool_name="query_ticket_status",
        raw_args={"ticket_no": committed.ticket_no},
        ctx=direct_ctx,
    )
    assert isinstance(missing_auth, QueryTicketStatusOutput)
    assert missing_auth.verified is False
    assert missing_auth.error_code == "MISSING_AUTH"

    ok_query = registry.execute(
        agent_name="after_sales_agent",
        tool_name="query_ticket_status",
        raw_args={"ticket_no": committed.ticket_no, "phone_last4": "4321"},
        ctx=direct_ctx,
    )
    assert isinstance(ok_query, QueryTicketStatusOutput)
    assert ok_query.verified is True
    assert ok_query.tickets[0].status == "PENDING_REVIEW"

    # Also verify search_policy_faq tool through registry
    faq_res = registry.execute(
        agent_name="policy_faq_agent",
        tool_name="search_policy_faq",
        raw_args={"query": "七天无理由退货规则", "top_k": 3},
        ctx=direct_ctx,
    )
    assert faq_res.confident is True
    assert len(faq_res.hits) >= 1


def test_ops_ticket_state_machine_and_409_on_invalid_transition(seeded_env):
    repo, _registry, _summary, _settings = seeded_env
    ticket_no = "TKT202611240001"

    # Direct PENDING_REVIEW -> RESOLVED is forbidden
    with pytest.raises(TicketStateConflictError):
        repo.review_service_ticket_atomic(
            ticket_no=ticket_no,
            action="RESOLVED",
            operator_note="试图跳过审批",
            reviewed_by="op_admin",
            request_id="req_skip_001",
            payload_sha256="hash_skip_001",
        )

    # Legal transition PENDING_REVIEW -> APPROVED
    approved, replayed = repo.review_service_ticket_atomic(
        ticket_no=ticket_no,
        action="APPROVED",
        operator_note="核实换货凭证通过",
        reviewed_by="op_admin",
        request_id="req_app_001",
        payload_sha256="hash_app_001",
    )
    assert replayed is False
    assert approved.status == "APPROVED"
    assert approved.reviewed_by == "op_admin"

    # Idempotent replay with same request_id + same payload
    replayed_ticket, is_replay = repo.review_service_ticket_atomic(
        ticket_no=ticket_no,
        action="APPROVED",
        operator_note="核实换货凭证通过",
        reviewed_by="op_admin",
        request_id="req_app_001",
        payload_sha256="hash_app_001",
    )
    assert is_replay is True
    assert replayed_ticket.status == "APPROVED"

    # Same request_id with mismatched payload raises IdempotencyConflictError (409)
    with pytest.raises(IdempotencyConflictError):
        repo.review_service_ticket_atomic(
            ticket_no=ticket_no,
            action="REJECTED",
            operator_note="改判",
            reviewed_by="op_admin",
            request_id="req_app_001",
            payload_sha256="hash_diff_002",
        )

    # Duplicate APPROVED -> APPROVED raises TicketStateConflictError (409)
    with pytest.raises(TicketStateConflictError):
        repo.review_service_ticket_atomic(
            ticket_no=ticket_no,
            action="APPROVED",
            operator_note="重复批准",
            reviewed_by="op_admin",
            request_id="req_app_002",
            payload_sha256="hash_app_002",
        )

    # Legal transition APPROVED -> RESOLVED
    resolved, _ = repo.review_service_ticket_atomic(
        ticket_no=ticket_no,
        action="RESOLVED",
        operator_note="已完成新键盘寄出",
        reviewed_by="op_admin",
        request_id="req_res_001",
        payload_sha256="hash_res_001",
    )
    assert resolved.status == "RESOLVED"

    # Verify ops_review audit events were appended to agent_events
    events = repo.get_events("conv_seed_001")
    ops_events = [e for e in events if e.event_type == "ops_review"]
    assert len(ops_events) == 2
    meta0 = json.loads(ops_events[0].metadata_json)
    meta1 = json.loads(ops_events[1].metadata_json)
    assert meta0["from_status"] == "PENDING_REVIEW" and meta0["to_status"] == "APPROVED"
    assert meta1["from_status"] == "APPROVED" and meta1["to_status"] == "RESOLVED"
    assert meta1["reviewed_by"] == "op_admin"

    # Terminal state RESOLVED -> APPROVED is forbidden
    with pytest.raises(TicketStateConflictError):
        repo.review_service_ticket_atomic(
            ticket_no=ticket_no,
            action="APPROVED",
            operator_note="终态重开",
            reviewed_by="op_admin",
            request_id="req_term_001",
            payload_sha256="hash_term_001",
        )

    with pytest.raises(TicketNotFoundError):
        repo.review_service_ticket_atomic(
            ticket_no="TKT9999999999",
            action="APPROVED",
            operator_note=None,
            reviewed_by="op_admin",
            request_id="req_404_001",
            payload_sha256="hash_404_001",
        )


def test_product_search_excludes_category_only_irrelevant_items(seeded_env):
    repo, registry, _summary, _settings = seeded_env
    ctx = ToolContext(customer_id="cust_001", conversation_id="conv_search")

    res = registry.execute(
        agent_name="product_agent",
        tool_name="search_products",
        raw_args={"keyword": "降噪耳机", "limit": 20},
        ctx=ctx,
    )
    ids = {item.sku_id for item in res.items}
    assert {"SKU-AUD-001", "SKU-AUD-002", "SKU-AUD-003"} <= ids
    # Same category but not headphones: microphone, speaker, DAC and carrying case must not appear
    assert not ids & {"SKU-AUD-004", "SKU-AUD-005", "SKU-AUD-006", "SKU-ACC-006"}

    # Name-level product-type constraints for other explicit product words
    kbd_ids = {i.sku_id for i in registry.execute(
        agent_name="product_agent", tool_name="search_products", raw_args={"keyword": "机械键盘", "limit": 20}, ctx=ctx
    ).items}
    assert kbd_ids == {"SKU-KBD-001", "SKU-KBD-002", "SKU-KBD-005"}
    mouse_ids = {i.sku_id for i in registry.execute(
        agent_name="product_agent", tool_name="search_products", raw_args={"keyword": "鼠标", "limit": 20}, ctx=ctx
    ).items}
    assert "SKU-KBD-006" not in mouse_ids and "SKU-ACC-005" not in mouse_ids and "SKU-KBD-003" in mouse_ids

    # Explicit category queries still return the whole category
    _total, cat_rows = repo.search_products(keyword="降噪耳机与音频类目", limit=20)
    assert {"SKU-AUD-005", "SKU-AUD-004"} <= {r.sku_id for r in cat_rows}
    _total2, cat_filter_rows = repo.search_products(keyword="耳机", category="降噪耳机与音频", limit=20)
    assert "SKU-AUD-005" in {r.sku_id for r in cat_filter_rows}

"""Tests for REQ-01 & REQ-02: 5-agent routing, bidirectional handoff, 8-slot blackboard, and bounded follow-ups."""

from __future__ import annotations

from pathlib import Path

import pytest

from ecom_agent.config import AppSettings
from ecom_agent.db import EcomRepository, create_sqlite_engine, seed_database
from ecom_agent.knowledge import PolicyFaqRetriever, load_policy_faq
from ecom_agent.runtime import (
    AgentOrchestrator,
    ConversationContext,
    DeterministicRuleProvider,
    ProviderTurnResult,
)
from ecom_agent.tools import build_default_tool_registry


@pytest.fixture()
def orchestrator_env(tmp_path: Path):
    settings = AppSettings()
    db_file = tmp_path / "routing_ctx.db"
    engine = create_sqlite_engine(f"sqlite:///{db_file.as_posix()}")
    repo = EcomRepository(engine)
    seed_database(repo, settings.seed_catalog_orders_path)
    docs = load_policy_faq(settings.policy_faq_path)
    retriever = PolicyFaqRetriever(docs)
    registry = build_default_tool_registry(repo, retriever)
    orch = AgentOrchestrator(
        registry=registry,
        provider=DeterministicRuleProvider(),
        settings=settings,
    )
    return orch, repo, registry, settings


@pytest.mark.parametrize(
    ("message", "expected_agent", "expected_intent"),
    [
        ("500元以内的蓝牙降噪耳机有哪些？", "product_agent", "PRODUCT"),
        ("查下订单 ORD20261101001 物流，尾号 4321", "order_logistics_agent", "ORDER_LOGISTICS"),
        ("订单 ORD20261101002 尾号 4321 我要退货，键盘划痕，13812344321", "after_sales_agent", "AFTER_SALES"),
        ("入耳式耳机撕掉防伪封条还能无理由退货吗？", "policy_faq_agent", "POLICY_FAQ"),
    ],
)
def test_triage_routes_all_four_domains(orchestrator_env, message, expected_agent, expected_intent):
    orch, _repo, _reg, _cfg = orchestrator_env
    res = orch.run_turn(
        customer_id="cust_001",
        conversation_id="conv_route_1",
        turn_no=1,
        user_message=message,
        current_agent="triage_agent",
        context=ConversationContext(),
        history_messages=[],
    )
    assert res.current_agent == expected_agent
    assert res.updated_context.pending_intent == expected_intent
    assert res.handoff_hops == 1
    assert res.routing_loops == 0


def test_bidirectional_handoff_between_specialists(orchestrator_env):
    orch, _repo, _reg, _cfg = orchestrator_env
    r1 = orch.run_turn(
        customer_id="cust_001",
        conversation_id="conv_bidir",
        turn_no=1,
        user_message="查下订单 ORD20261101001 物流，尾号 4321",
        current_agent="triage_agent",
        context=ConversationContext(),
        history_messages=[],
    )
    assert r1.current_agent == "order_logistics_agent"

    r2 = orch.run_turn(
        customer_id="cust_001",
        conversation_id="conv_bidir",
        turn_no=2,
        user_message="外包装破损了我要申请换货，手机 13812344321",
        current_agent=r1.current_agent,
        context=r1.updated_context,
        history_messages=[
            {"role": "user", "content": r1.user_message_redacted},
            {"role": "assistant", "content": r1.reply},
        ],
    )
    assert r2.current_agent == "after_sales_agent"
    assert r2.handoff_hops == 2
    assert r2.routing_loops == 0
    assert r2.updated_context.active_order_no == "ORD20261101001"
    assert r2.updated_context.phone_last4 == "4321"
    assert len(r2.staged_tickets) == 1
    assert r2.staged_tickets[0].ticket_type == "EXCHANGE"


def test_handoff_hop_limit_prevents_infinite_loop(orchestrator_env):
    _orch, _repo, registry, settings = orchestrator_env

    class _PingPongProvider:
        provider_name = "PingPongProvider"

        def complete_turn(self, **kwargs):
            agent = kwargs["agent_name"]
            target = "product_agent" if agent == "triage_agent" else "triage_agent"
            return ProviderTurnResult(
                action_type="handoff",
                target_agent=target,
                provider_name=self.provider_name,
            )

    loop_orch = AgentOrchestrator(registry=registry, provider=_PingPongProvider(), settings=settings)
    res = loop_orch.run_turn(
        customer_id="cust_001",
        conversation_id="conv_loop",
        turn_no=1,
        user_message="推荐一款降噪耳机",
        current_agent="triage_agent",
        context=ConversationContext(),
        history_messages=[],
    )
    assert res.handoff_hops <= 3
    assert res.routing_loops == 0
    assert "人工" in res.reply or "循环" in res.reply


def test_conversation_context_eight_slots_pydantic_validation():
    ctx = ConversationContext(
        customer_name="林先生",
        phone_last4="4321",
        active_order_no="ORD20261101001",
        active_sku_id="SKU-AUD-001",
        pending_intent="ORDER_LOGISTICS",
        ticket_type=None,
        issue_summary=None,
        contact_info="138****4321",
    )
    assert len(ctx.eight_slots_dict()) == 8

    with pytest.raises(Exception):
        ConversationContext(phone_last4="12ab")

    with pytest.raises(Exception):
        ConversationContext(active_order_no="INVALID")


def test_followup_bounded_two_questions_and_four_turns(orchestrator_env):
    orch, _repo, _reg, _cfg = orchestrator_env
    ctx = ConversationContext()
    curr = "triage_agent"
    hist: list[dict[str, str]] = []

    r1 = orch.run_turn(
        customer_id="cust_001",
        conversation_id="conv_fup",
        turn_no=1,
        user_message="我要退货",
        current_agent=curr,
        context=ctx,
        history_messages=hist,
    )
    assert len(r1.updated_context.asked_slots) <= 2
    assert r1.updated_context.followup_turns == 1
    ctx = r1.updated_context
    curr = r1.current_agent

    # Exhaust 4 turns with unhelpful replies
    for turn_no in range(2, 6):
        res = orch.run_turn(
            customer_id="cust_001",
            conversation_id="conv_fup",
            turn_no=turn_no,
            user_message="不知道，忘了",
            current_agent=curr,
            context=ctx,
            history_messages=hist,
        )
        ctx = res.updated_context
        curr = res.current_agent

    assert ctx.followup_turns == 0
    assert "人工" in res.reply


def test_10_plus_turns_slot_retention_and_explicit_correction(orchestrator_env):
    orch, _repo, _reg, _cfg = orchestrator_env
    ctx = ConversationContext()
    curr = "triage_agent"
    hist: list[dict[str, str]] = []

    turns = [
        "订单 ORD20261101001 尾号 4321 查一下物流",
        "推荐个降噪耳机",
        "看看 SKU-AUD-002 规格",
        "再看看机械键盘",
        "有扩展坞吗",
        "有移动电源吗",
        "现货几点截单？",
        "运费险赔多少？",
        "质保几年？",
        "积分怎么算？",
        "7天价保怎么申请？",
        "帮我再查一下刚才那个订单",
    ]
    for idx, msg in enumerate(turns, start=1):
        res = orch.run_turn(
            customer_id="cust_001",
            conversation_id="conv_12t",
            turn_no=idx,
            user_message=msg,
            current_agent=curr,
            context=ctx,
            history_messages=hist,
        )
        ctx = res.updated_context
        curr = res.current_agent
        hist.append({"role": "user", "content": res.user_message_redacted})
        hist.append({"role": "assistant", "content": res.reply})

    assert ctx.active_order_no == "ORD20261101001"
    assert ctx.phone_last4 == "4321"

    # Explicit overwrite + negation clear
    r_corr = orch.run_turn(
        customer_id="cust_001",
        conversation_id="conv_12t",
        turn_no=13,
        user_message="不对，不是 ORD20261101001，改查 ORD20261101002",
        current_agent=curr,
        context=ctx,
        history_messages=hist,
    )
    assert r_corr.updated_context.active_order_no == "ORD20261101002"
    assert r_corr.updated_context.phone_last4 == "4321"
    assert any(
        e.slot_name == "active_order_no" and e.reason == "overwrite"
        for e in r_corr.updated_context.slot_audit_log
    )

    r_neg = orch.run_turn(
        customer_id="cust_001",
        conversation_id="conv_12t",
        turn_no=14,
        user_message="订单号好像不是这个",
        current_agent=r_corr.current_agent,
        context=r_corr.updated_context,
        history_messages=hist,
    )
    assert r_neg.updated_context.active_order_no is None


@pytest.mark.parametrize(
    ("message", "expected_ticket_type"),
    [
        ("我要申请退货，订单 ORD20261101002", "RETURN"),
        ("不是退货，我要换货，订单 ORD20261101002", "EXCHANGE"),
        ("订单 ORD20261103003 一直没发我要催发货", "URGE_SHIPPING"),
        ("帮我给订单 ORD20261104001 申请开发票", "INVOICE"),
        ("我要投诉刚买的耳机降价太快申请退差价", "COMPLAINT"),
    ],
)
def test_after_sales_ticket_type_extraction_and_override(orchestrator_env, message, expected_ticket_type):
    orch, _repo, _reg, _cfg = orchestrator_env
    res = orch.run_turn(
        customer_id="cust_001",
        conversation_id=f"conv_tt_{expected_ticket_type}",
        turn_no=1,
        user_message=message,
        current_agent="triage_agent",
        context=ConversationContext(),
        history_messages=[],
    )
    assert res.updated_context.pending_intent == "AFTER_SALES"
    assert res.updated_context.ticket_type == expected_ticket_type


def test_intent_cancellation_clears_after_sales_slots(orchestrator_env):
    orch, _repo, _reg, _cfg = orchestrator_env
    ctx = ConversationContext(
        phone_last4="4321",
        active_order_no="ORD20261101001",
        pending_intent="AFTER_SALES",
        ticket_type="RETURN",
        issue_summary="申请退货",
    )
    res = orch.run_turn(
        customer_id="cust_001",
        conversation_id="conv_cancel_intent",
        turn_no=2,
        user_message="算了不退了，帮我查下发货了吗",
        current_agent="after_sales_agent",
        context=ctx,
        history_messages=[],
    )
    assert res.updated_context.pending_intent == "ORDER_LOGISTICS"
    assert res.updated_context.ticket_type is None
    assert res.updated_context.issue_summary is None
    assert res.updated_context.active_order_no == "ORD20261101001"
    assert res.updated_context.phone_last4 == "4321"


def test_ticket_created_state_survives_followup_turn(orchestrator_env):
    orch, _repo, _reg, _cfg = orchestrator_env

    def run(turn_no, message, ctx, agent):
        return orch.run_turn(
            customer_id="cust_001",
            conversation_id="conv_ticket_state",
            turn_no=turn_no,
            user_message=message,
            current_agent=agent,
            context=ctx,
            history_messages=[],
        )

    r1 = run(1, "订单 ORD20261101002 尾号 4321 我要退货，键盘划痕，13812344321", ConversationContext(), "triage_agent")
    assert len(r1.staged_tickets) == 1
    ticket_no = r1.staged_tickets[0].ticket_no
    ctx = r1.updated_context
    assert ctx.ticket_submission_state == "CREATED"
    assert ctx.last_created_ticket_no == ticket_no
    assert ctx.issue_summary is None
    assert ctx.ticket_type == "RETURN"
    assert len(ctx.eight_slots_dict()) == 8

    agent = r1.current_agent
    for turn_no, message in ((2, "好的"), (3, "确认申请退货"), (4, "谢谢")):
        res = run(turn_no, message, ctx, agent)
        assert res.staged_tickets == []
        assert res.tools_used == 0
        assert res.degraded is False
        assert res.updated_context.ticket_submission_state == "CREATED"
        assert res.updated_context.last_created_ticket_no == ticket_no
        assert ticket_no in res.reply
        ctx, agent = res.updated_context, res.current_agent

    # A different order restarts collection and must never reuse the masked contact
    r5 = run(5, "我要退货，订单 ORD20261101001，耳机有噪音", ctx, agent)
    assert r5.updated_context.ticket_submission_state == "COLLECTING"
    assert r5.staged_tickets == []
    assert r5.degraded is False
    assert "手机号" in r5.reply


def test_loop_guard_attempts_are_observable(orchestrator_env):
    _orch, _repo, registry, settings = orchestrator_env

    class _PingPongProvider:
        provider_name = "PingPongProvider"

        def complete_turn(self, **kwargs):
            agent = kwargs["agent_name"]
            target = "product_agent" if agent == "triage_agent" else "triage_agent"
            return ProviderTurnResult(action_type="handoff", target_agent=target, provider_name=self.provider_name)

    loop_orch = AgentOrchestrator(registry=registry, provider=_PingPongProvider(), settings=settings)
    res = loop_orch.run_turn(
        customer_id="cust_001",
        conversation_id="conv_loop_obs",
        turn_no=1,
        user_message="推荐一款降噪耳机",
        current_agent="triage_agent",
        context=ConversationContext(),
        history_messages=[],
    )
    assert res.routing_loops == 0  # no loop was actually completed
    assert res.loop_guard_attempts >= 1  # but blocked attempts are observable
    guard_events = [
        e for e in res.events if e["event_type"] == "guardrail_check" and e["metadata"].get("guardrail_name") == "loop_guard"
    ]
    assert guard_events and guard_events[0]["metadata"]["passed"] is False
    assert guard_events[0]["metadata"]["reason_code"] == "LOOP_GUARD_BLOCKED"
    message_event = [e for e in res.events if e["event_type"] == "message"][-1]
    assert message_event["metadata"]["perf_summary"]["loop_guard_triggered"] is True
    assert message_event["metadata"]["perf_summary"]["loop_guard_attempts"] == res.loop_guard_attempts


def test_product_detail_matches_named_model_and_updates_active_sku(orchestrator_env):
    orch, _repo, _reg, _cfg = orchestrator_env

    r1 = orch.run_turn(
        customer_id="cust_001",
        conversation_id="conv_prod_detail",
        turn_no=1,
        user_message="推荐 500 元以内的降噪耳机",
        current_agent="triage_agent",
        context=ConversationContext(),
        history_messages=[],
    )
    assert r1.current_agent == "product_agent"
    assert "SKU-AUD-001" in r1.reply and "SKU-AUD-007" in r1.reply

    r2 = orch.run_turn(
        customer_id="cust_001",
        conversation_id="conv_prod_detail",
        turn_no=2,
        user_message="给我讲解一下声韵 OpenFit 开放式挂耳运动蓝牙耳机这款商品的详细参数",
        current_agent=r1.current_agent,
        context=r1.updated_context,
        history_messages=[
            {"role": "user", "content": r1.user_message_redacted},
            {"role": "assistant", "content": r1.reply},
        ],
    )
    assert r2.current_agent == "product_agent"
    assert "SKU-AUD-007" in r2.reply
    assert "不入耳钛丝耳挂" in r2.reply
    assert "运动不闷耳" in r2.reply
    assert "SKU-AUD-001" not in r2.reply
    assert "为您找到以下店内商品" not in r2.reply
    assert r2.updated_context.active_sku_id == "SKU-AUD-007"

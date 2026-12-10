"""Phase-2 pure in-memory controllable multi-agent orchestrator (0 write locks)."""

from __future__ import annotations

import time
from typing import Any

from pydantic import BaseModel, Field

from ecom_agent.agents import AGENT_REGISTRY
from ecom_agent.config import AppSettings
from ecom_agent.guardrails import (
    RelevanceGuardrail,
    SafetyInjectionGuardrail,
    redact_context_for_llm,
    redact_text,
)
from ecom_agent.knowledge.citation_verifier import verify_faq_citations
from ecom_agent.runtime.context_store import (
    ConversationContext,
    extract_and_update_context,
)
from ecom_agent.runtime.events import EventCollector
from ecom_agent.runtime.llm_provider import (
    DeterministicRuleProvider,
    LLMProvider,
    ProviderFailureError,
    ProviderTurnResult,
)
from ecom_agent.tools.registry import ToolContext, ToolRegistry
from ecom_agent.tools.validator import (
    CreateServiceTicketOutput,
    PendingTicketDraft,
    ProductDetailOutput,
    SearchPolicyFaqOutput,
    SearchProductsOutput,
    ToolPermissionError,
    ToolValidationError,
    UnregisteredToolError,
)

MAX_HANDOFF_HOPS = 3
MAX_TOOLS_PER_TURN = 4
MAX_STEPS_PER_TURN = 6
SLIDING_WINDOW_TURNS = 10  # 20 messages max passed to LLM


def _perf(
    *,
    orchestration_ms: float,
    provider_ms: float = 0.0,
    tool_ms: float = 0.0,
    handoff_hops: int = 0,
    tools_used: int = 0,
    steps_used: int = 0,
    degraded: bool = False,
    routing_loops: int = 0,
    loop_guard_attempts: int = 0,
) -> dict[str, Any]:
    """Per-turn performance summary stored on the final `message` event."""
    return {
        "orchestration_ms": round(orchestration_ms, 3),
        "provider_ms": round(provider_ms, 3),
        "tool_ms": round(tool_ms, 3),
        "handoff_hops": handoff_hops,
        "tools_used": tools_used,
        "steps_used": steps_used,
        "degraded": degraded,
        "routing_loops": routing_loops,
        "loop_guard_attempts": loop_guard_attempts,
        "loop_guard_triggered": loop_guard_attempts > 0,
    }


class OrchestratorTurnResult(BaseModel):
    """Pure in-memory result of Phase 2 ready for Phase 3 single short atomic commit."""

    reply: str
    user_message_redacted: str
    current_agent: str
    updated_context: ConversationContext
    degraded: bool
    guardrail_blocked: bool
    guardrail_reason_code: str = "OK"
    provider_used: str
    handoff_hops: int
    routing_loops: int
    steps_used: int
    tools_used: int
    loop_guard_attempts: int = 0
    provider_ms: float = 0.0
    tool_ms: float = 0.0
    orchestration_ms: float = 0.0
    events: list[dict[str, Any]] = Field(default_factory=list)
    staged_tickets: list[PendingTicketDraft] = Field(default_factory=list)
    tool_calls_made: list[dict[str, Any]] = Field(default_factory=list)


class AgentOrchestrator:
    """Bounded orchestrator executing guardrails, blackboard updates, handoffs, and tools."""

    def __init__(
        self,
        *,
        registry: ToolRegistry,
        provider: LLMProvider | None = None,
        fallback_provider: LLMProvider | None = None,
        settings: AppSettings | None = None,
    ) -> None:
        self._registry = registry
        self._settings = settings or AppSettings()
        self._fallback = fallback_provider or DeterministicRuleProvider()
        self._primary = provider or self._fallback
        self._safety_guard = SafetyInjectionGuardrail()
        self._relevance_guard = RelevanceGuardrail()

    def run_turn(
        self,
        *,
        customer_id: str,
        conversation_id: str,
        turn_no: int,
        user_message: str,
        current_agent: str,
        context: ConversationContext,
        history_messages: list[dict[str, str]],
    ) -> OrchestratorTurnResult:
        t_turn_start = time.perf_counter()
        extra_secrets = tuple(
            s for s in (self._settings.llm_api_key, self._settings.operator_token) if s
        )
        collector = EventCollector(extra_secrets=extra_secrets)
        user_msg_redacted, _ = redact_text(user_message, extra_secrets=extra_secrets)

        # 1. Layer-1 Safety & Injection Guardrail (zero LLM / zero tools / zero slot mutation)
        t_guard = time.perf_counter()
        safety_dec = self._safety_guard.evaluate(
            user_message, active_order_no=context.active_order_no
        )
        safety_ms = (time.perf_counter() - t_guard) * 1000.0
        collector.record(
            event_type="guardrail_check",
            agent_name="guardrail_pipeline",
            content=f"safety_injection: {safety_dec.reason_code}",
            metadata={
                "guardrail_name": safety_dec.guardrail_name,
                "stage": safety_dec.stage,
                "passed": safety_dec.passed,
                "reason_code": safety_dec.reason_code,
                "redacted_count": 0,
                "duration_ms": round(safety_ms, 3),
            },
            latency_ms=int(safety_ms),
        )
        if not safety_dec.passed:
            reply_red, _ = redact_text(safety_dec.refusal_message, extra_secrets=extra_secrets)
            collector.record(
                event_type="message",
                agent_name=current_agent,
                content=reply_red,
                metadata={
                    "degraded": False,
                    "provider_name": "guardrail_short_circuit",
                    "steps_used": 0,
                    "tools_used": 0,
                    "perf_summary": _perf(
                        orchestration_ms=(time.perf_counter() - t_turn_start) * 1000.0,
                    ),
                },
            )
            return OrchestratorTurnResult(
                reply=reply_red,
                user_message_redacted=user_msg_redacted,
                current_agent=current_agent,
                updated_context=context,
                degraded=False,
                guardrail_blocked=True,
                guardrail_reason_code=safety_dec.reason_code,
                provider_used="guardrail_short_circuit",
                handoff_hops=0,
                routing_loops=0,
                steps_used=0,
                tools_used=0,
                events=collector.to_dicts(),
                staged_tickets=[],
                tool_calls_made=[],
            )

        # 2. Layer-2 Relevance Guardrail
        has_active_ctx = context.pending_intent != "NONE" or bool(context.active_order_no)
        t_guard2 = time.perf_counter()
        rel_dec = self._relevance_guard.evaluate(user_message, has_active_context=has_active_ctx)
        relevance_ms = (time.perf_counter() - t_guard2) * 1000.0
        collector.record(
            event_type="guardrail_check",
            agent_name="guardrail_pipeline",
            content=f"relevance: {rel_dec.reason_code}",
            metadata={
                "guardrail_name": rel_dec.guardrail_name,
                "stage": rel_dec.stage,
                "passed": rel_dec.passed,
                "reason_code": rel_dec.reason_code,
                "redacted_count": 0,
                "duration_ms": round(relevance_ms, 3),
            },
            latency_ms=int(relevance_ms),
        )
        if not rel_dec.passed:
            reply_red, _ = redact_text(rel_dec.refusal_message, extra_secrets=extra_secrets)
            collector.record(
                event_type="message",
                agent_name=current_agent,
                content=reply_red,
                metadata={
                    "degraded": False,
                    "provider_name": "guardrail_short_circuit",
                    "steps_used": 0,
                    "tools_used": 0,
                    "perf_summary": _perf(
                        orchestration_ms=(time.perf_counter() - t_turn_start) * 1000.0,
                    ),
                },
            )
            return OrchestratorTurnResult(
                reply=reply_red,
                user_message_redacted=user_msg_redacted,
                current_agent=current_agent,
                updated_context=context,
                degraded=False,
                guardrail_blocked=True,
                guardrail_reason_code=rel_dec.reason_code,
                provider_used="guardrail_short_circuit",
                handoff_hops=0,
                routing_loops=0,
                steps_used=0,
                tools_used=0,
                events=collector.to_dicts(),
                staged_tickets=[],
                tool_calls_made=[],
            )

        # 3. Context blackboard extraction, overwrite & negation
        ctx, transient_raw_contact, updated_slots = extract_and_update_context(
            context, user_message, turn_no=turn_no
        )
        if updated_slots:
            collector.record(
                event_type="context_update",
                agent_name=current_agent,
                content=f"更新槽位: {', '.join(updated_slots)}",
                metadata={
                    "updated_slots": updated_slots,
                    "pending_intent": ctx.pending_intent,
                    "followup_turns": ctx.followup_turns,
                },
            )

        # Prepare sliding window (W=10 turns = max 20 messages) with zero plaintext PII
        window_msgs = history_messages[-(SLIDING_WINDOW_TURNS * 2 - 1) :]
        llm_messages: list[dict[str, str]] = []
        for m in window_msgs:
            red_m, _ = redact_text(m.get("content", ""), extra_secrets=extra_secrets)
            llm_messages.append({"role": m.get("role", "user"), "content": red_m})
        llm_messages.append({"role": "user", "content": user_msg_redacted})

        staged_tickets: list[PendingTicketDraft] = []
        tool_ctx = ToolContext(
            customer_id=customer_id,
            conversation_id=conversation_id,
            staged_tickets=staged_tickets,
        )

        active_agent = current_agent if current_agent in AGENT_REGISTRY else "triage_agent"
        visited_specialists: set[str] = set()
        if active_agent != "triage_agent":
            visited_specialists.add(active_agent)

        handoff_hops = 0
        routing_loops = 0
        loop_guard_attempts = 0
        provider_ms = 0.0
        tool_ms_total = 0.0
        steps_used = 0
        tools_used = 0
        degraded = False
        active_provider: LLMProvider = self._primary
        provider_used = self._primary.provider_name
        tool_observations: list[dict[str, Any]] = []
        tool_calls_made: list[dict[str, Any]] = []
        final_reply = ""
        last_faq_output: SearchPolicyFaqOutput | None = None

        while steps_used < MAX_STEPS_PER_TURN:
            steps_used += 1
            agent_def = AGENT_REGISTRY[active_agent]
            safe_slots = redact_context_for_llm(ctx.model_dump(), extra_secrets=extra_secrets)
            # Boolean flag only (never the raw contact): lets providers know whether a usable raw
            # contact exists for this turn without exposing PII to any provider.
            safe_slots["_has_transient_raw_contact"] = bool(transient_raw_contact)
            safe_obs, _ = redact_text("ok", extra_secrets=extra_secrets)
            _ = safe_obs  # keep linter happy

            turn_decision: ProviderTurnResult
            t_prov = time.perf_counter()
            try:
                turn_decision = active_provider.complete_turn(
                    agent_name=active_agent,
                    system_prompt=agent_def.system_prompt,
                    messages=llm_messages,
                    tools_schema=[],
                    context_slots=safe_slots,
                    tool_observations=tool_observations,
                    timeout_seconds=self._settings.llm_timeout_seconds,
                )
            except ProviderFailureError as exc:
                degraded = True
                active_provider = self._fallback
                provider_used = f"{self._fallback.provider_name}(fallback)"
                turn_decision = self._fallback.complete_turn(
                    agent_name=active_agent,
                    system_prompt=agent_def.system_prompt,
                    messages=llm_messages,
                    tools_schema=[],
                    context_slots=safe_slots,
                    tool_observations=tool_observations,
                    timeout_seconds=self._settings.llm_timeout_seconds,
                )
                turn_decision.degraded = True
                collector.record(
                    event_type="context_update",
                    agent_name=active_agent,
                    content="模型调用故障，已熔断降级至离线规则引擎",
                    metadata={"degraded": True, "fallback_reason": str(exc)[:160]},
                )
            provider_ms += (time.perf_counter() - t_prov) * 1000.0

            # Validate action legality; illegal proposals from online model trigger safe fallback
            if turn_decision.action_type == "handoff":
                target = turn_decision.target_agent or ""
                if target not in agent_def.allowed_handoffs or handoff_hops >= MAX_HANDOFF_HOPS:
                    loop_guard_attempts += 1
                    collector.record(
                        event_type="guardrail_check",
                        agent_name="guardrail_pipeline",
                        content=f"循环保护拦截: {active_agent} -> {target}",
                        metadata={
                            "guardrail_name": "loop_guard",
                            "stage": "runtime",
                            "passed": False,
                            "reason_code": "LOOP_GUARD_BLOCKED",
                            "from_agent": active_agent,
                            "to_agent": target,
                            "loop_guard_attempts": loop_guard_attempts,
                        },
                    )
                    final_reply = (
                        "抱歉，当前问题涉及多个业务环节，为避免来回转接，请点击转人工客服或补充更具体的订单/商品信息。"
                    )
                    break
                if target != "triage_agent" and target in visited_specialists:
                    # Prevent specialist loop A -> triage -> A in the same turn
                    loop_guard_attempts += 1
                    collector.record(
                        event_type="guardrail_check",
                        agent_name="guardrail_pipeline",
                        content=f"循环保护拦截: {active_agent} -> {target}",
                        metadata={
                            "guardrail_name": "loop_guard",
                            "stage": "runtime",
                            "passed": False,
                            "reason_code": "LOOP_GUARD_BLOCKED",
                            "from_agent": active_agent,
                            "to_agent": target,
                            "loop_guard_attempts": loop_guard_attempts,
                        },
                    )
                    final_reply = (
                        "抱歉，检测到多轮路由循环趋势，已自动停止跳转。请补充清晰诉求或转人工客服处理。"
                    )
                    break

                handoff_hops += 1
                if target != "triage_agent":
                    visited_specialists.add(target)
                collector.record(
                    event_type="handoff",
                    agent_name=active_agent,
                    content=f"{active_agent} -> {target}",
                    metadata={
                        "from_agent": active_agent,
                        "to_agent": target,
                        "reason": f"pending_intent={ctx.pending_intent}",
                    },
                    latency_ms=turn_decision.latency_ms,
                )
                active_agent = target
                continue

            if turn_decision.action_type == "tool_call":
                if tools_used >= MAX_TOOLS_PER_TURN:
                    final_reply = self._synthesize_budget_convergence_reply(ctx, tool_observations)
                    break

                tool_name = turn_decision.tool_name or ""
                raw_args = dict(turn_decision.tool_args)
                # Inject transient raw contact ONLY in memory for create_service_ticket validation.
                # A masked blackboard contact is NEVER substituted as a raw contact.
                if (
                    tool_name == "create_service_ticket"
                    and raw_args.get("contact") == "__USE_TRANSIENT_OR_MASKED__"
                    and transient_raw_contact
                ):
                    raw_args["contact"] = transient_raw_contact

                args_redacted, _ = redact_text(str(raw_args), extra_secrets=extra_secrets)
                tools_used += 1
                collector.record(
                    event_type="tool_call",
                    agent_name=active_agent,
                    content=f"调用 {tool_name}",
                    metadata={
                        "tool_name": tool_name,
                        "args_redacted": args_redacted,
                        "tool_index": tools_used,
                    },
                )

                t_tool = time.perf_counter()
                try:
                    out_model = self._registry.execute(
                        agent_name=active_agent,
                        tool_name=tool_name,
                        raw_args=raw_args,
                        ctx=tool_ctx,
                    )
                    out_dict = out_model.model_dump()
                    tool_elapsed = (time.perf_counter() - t_tool) * 1000.0
                    tool_ms_total += tool_elapsed
                    tool_ms = max(0, int(tool_elapsed))
                    if isinstance(out_model, SearchPolicyFaqOutput):
                        last_faq_output = out_model
                    if isinstance(out_model, SearchProductsOutput) and out_model.items:
                        ctx.recent_products = [
                            {"sku_id": item.sku_id, "name": item.name}
                            for item in out_model.items[:5]
                        ]
                    if isinstance(out_model, ProductDetailOutput) and out_model.found:
                        ctx.active_sku_id = out_model.sku_id
                        collector.record(
                            event_type="context_update",
                            agent_name=active_agent,
                            content=f"锁定当前商品: {out_model.sku_id}",
                            metadata={"active_sku_id": out_model.sku_id},
                        )
                    if isinstance(out_model, CreateServiceTicketOutput) and out_model.created:
                        ctx.ticket_submission_state = "CREATED"
                        ctx.last_created_ticket_no = out_model.ticket_no
                        ctx.last_created_ticket_order_no = out_model.order_no
                        ctx.last_created_ticket_type = out_model.ticket_type
                        ctx.last_created_ticket_status = out_model.status or "PENDING_REVIEW"
                        ctx.last_created_ticket_contact_masked = out_model.contact_masked
                        # Clear pending-draft state (ticket_type is kept for blackboard/eval continuity)
                        ctx.issue_summary = None
                        ctx.followup_turns = 0
                        ctx.asked_slots = []
                        collector.record(
                            event_type="context_update",
                            agent_name=active_agent,
                            content=f"工单已创建: {out_model.ticket_no}",
                            metadata={
                                "ticket_created": out_model.ticket_no,
                                "ticket_submission_state": "CREATED",
                            },
                        )

                    tool_observations.append({"tool_name": tool_name, "output": out_dict})
                    tool_calls_made.append({"tool_name": tool_name, "args": raw_args})
                    collector.record(
                        event_type="tool_output",
                        agent_name=active_agent,
                        content=f"{tool_name} 执行完成",
                        metadata={
                            "tool_name": tool_name,
                            "success": True,
                            "latency_ms": tool_ms,
                            "summary_code": out_dict.get("error_code", "OK"),
                            "duration_ms": round(tool_elapsed, 3),
                        },
                        latency_ms=tool_ms,
                    )
                    continue
                except (UnregisteredToolError, ToolPermissionError, ToolValidationError) as exc:
                    tool_elapsed = (time.perf_counter() - t_tool) * 1000.0
                    tool_ms_total += tool_elapsed
                    tool_ms = max(0, int(tool_elapsed))
                    collector.record(
                        event_type="tool_output",
                        agent_name=active_agent,
                        content=f"{tool_name} 校验拒绝",
                        metadata={
                            "tool_name": tool_name,
                            "success": False,
                            "latency_ms": tool_ms,
                            "summary_code": type(exc).__name__,
                        },
                        latency_ms=tool_ms,
                    )
                    has_prior_val_err = any(
                        isinstance(o.get("output"), dict)
                        and o["output"].get("error_code") == "TOOL_VALIDATION_ERROR"
                        for o in tool_observations
                    )
                    if (
                        isinstance(exc, ToolValidationError)
                        and active_provider is not self._fallback
                        and steps_used < MAX_STEPS_PER_TURN - 1
                        and tools_used < MAX_TOOLS_PER_TURN
                        and not has_prior_val_err
                    ):
                        hint = (
                            "sku_id 必须是 SKU-XXX 格式（例如 SKU-AUD-003），可从上下文 recent_products 查找或先调用 "
                            "search_products(keyword=商品名) 获取 sku_id，切勿直接传中文商品名。"
                            if tool_name == "get_product_detail"
                            else f"工具 {tool_name} 参数校验失败：{exc}，请修正参数后重试。"
                        )
                        tool_observations.append(
                            {
                                "tool_name": tool_name,
                                "output": {"error_code": "TOOL_VALIDATION_ERROR", "hint": hint},
                            }
                        )
                        continue

                    # Fallback deterministically if online model proposed an illegal or unrecoverable tool call
                    degraded = True
                    active_provider = self._fallback
                    provider_used = f"{self._fallback.provider_name}(fallback)"
                    if steps_used < MAX_STEPS_PER_TURN:
                        continue
                    final_reply = "抱歉，请求参数校验未通过，请核对后重试。"
                    break

            # final_reply
            final_reply = turn_decision.reply_text
            if turn_decision.increment_followup:
                ctx.followup_turns += 1
                for slot in turn_decision.asked_slots:
                    if slot not in ctx.asked_slots:
                        ctx.asked_slots.append(slot)
            elif turn_decision.reset_followup:
                ctx.followup_turns = 0
                ctx.asked_slots = []
            break
        else:
            # Reached MAX_STEPS_PER_TURN (=6): deterministic convergence
            final_reply = self._synthesize_budget_convergence_reply(ctx, tool_observations)

        # Enforce FAQ citation verification on policy_faq_agent outputs
        if active_agent == "policy_faq_agent" and last_faq_output is not None:
            verified = verify_faq_citations(final_reply, last_faq_output)
            final_reply = verified.final_answer

        # Output PII redaction (0 plaintext leaks allowed)
        final_reply_red, red_cnt = redact_text(final_reply, extra_secrets=extra_secrets)
        if red_cnt > 0:
            collector.record(
                event_type="guardrail_check",
                agent_name="guardrail_pipeline",
                content="output PII redacted",
                metadata={
                    "guardrail_name": "pii_redactor",
                    "stage": "output",
                    "passed": True,
                    "reason_code": "PII_REDACTED",
                    "redacted_count": red_cnt,
                },
            )

        orchestration_ms = (time.perf_counter() - t_turn_start) * 1000.0
        collector.record(
            event_type="message",
            agent_name=active_agent,
            content=final_reply_red,
            metadata={
                "degraded": degraded,
                "provider_name": provider_used,
                "steps_used": steps_used,
                "tools_used": tools_used,
                "perf_summary": _perf(
                    orchestration_ms=orchestration_ms,
                    provider_ms=provider_ms,
                    tool_ms=tool_ms_total,
                    handoff_hops=handoff_hops,
                    tools_used=tools_used,
                    steps_used=steps_used,
                    degraded=degraded,
                    routing_loops=routing_loops,
                    loop_guard_attempts=loop_guard_attempts,
                ),
            },
        )

        return OrchestratorTurnResult(
            reply=final_reply_red,
            user_message_redacted=user_msg_redacted,
            current_agent=active_agent,
            updated_context=ctx,
            degraded=degraded,
            guardrail_blocked=False,
            guardrail_reason_code="OK",
            provider_used=provider_used,
            handoff_hops=handoff_hops,
            routing_loops=routing_loops,
            steps_used=steps_used,
            tools_used=tools_used,
            loop_guard_attempts=loop_guard_attempts,
            provider_ms=provider_ms,
            tool_ms=tool_ms_total,
            orchestration_ms=orchestration_ms,
            events=collector.to_dicts(),
            staged_tickets=staged_tickets,
            tool_calls_made=tool_calls_made,
        )

    @staticmethod
    def _synthesize_budget_convergence_reply(
        ctx: ConversationContext,
        observations: list[dict[str, Any]],
    ) -> str:
        detail_map: dict[str, dict[str, Any]] = {}
        for obs in observations:
            out = obs.get("output")
            if obs.get("tool_name") == "get_product_detail" and isinstance(out, dict) and out.get("found"):
                sku = str(out.get("sku_id", ""))
                if sku:
                    detail_map[sku] = out
        if detail_map:
            blocks: list[str] = ["为您汇总已查询到的商品详情："]
            for d in list(detail_map.values())[:3]:
                price = float(d.get("price_cents", 0)) / 100.0
                stock = int(d.get("stock_qty") or 0)
                specs = d.get("specs") or {}
                spec_text = "、".join(f"{k}: {v}" for k, v in specs.items()) if specs else "商品参数未标注"
                line = f"- **{d.get('name')}（{d.get('sku_id')}）**：¥{price:.2f}，库存 {stock} 件；核心规格：{spec_text}"
                if d.get("highlights"):
                    line += f"；亮点：{d['highlights']}"
                blocks.append(line)
            return "\n".join(blocks)

        search_obs = next(
            (
                obs
                for obs in reversed(observations)
                if obs.get("tool_name") == "search_products"
                and isinstance(obs.get("output"), dict)
                and obs["output"].get("items")
            ),
            None,
        )
        if search_obs is not None:
            lines = ["为您找到以下店内商品："]
            for idx, item in enumerate(search_obs["output"]["items"][:3], start=1):
                price = float(item.get("price_cents", 0)) / 100.0
                stock_text = f"有货({item['stock_qty']}件)" if item.get("is_available") else "暂时缺货"
                lines.append(f"{idx}. {item['name']}（{item['sku_id']}）- ¥{price:.2f}，{stock_text}")
            return "\n".join(lines)

        if observations:
            last = observations[-1]
            return (
                f"已完成本轮核心查询（{last['tool_name']}），受单轮步数预算限制已为您汇总当前进度；"
                "如需继续操作或创建售后工单，请告知您的下一步需求。"
            )
        return (
            f"当前咨询意图为 {ctx.pending_intent}，受单轮执行步数限制已为您暂停扩展调用，"
            "请补充更明确的订单号或商品名称，或点击转人工客服协助处理。"
        )

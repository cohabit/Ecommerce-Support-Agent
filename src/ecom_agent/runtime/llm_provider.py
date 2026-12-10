"""Unified LLMProvider abstraction, OpenAI-compatible client, DeterministicRuleProvider, and FaultInjectedProvider."""

from __future__ import annotations

import json
import re
import time
from typing import Any, Literal, Protocol

import httpx
from pydantic import BaseModel, Field

from ecom_agent.agents import AGENT_REGISTRY
from ecom_agent.knowledge.citation_verifier import build_honest_refusal_response
from ecom_agent.runtime.context_store import ConversationContext, infer_intent_from_message

_MAX_FOLLOWUP_QUESTIONS = 2
_MAX_FOLLOWUP_TURNS = 4

_INTENT_TO_AGENT: dict[str, str] = {
    "PRODUCT": "product_agent",
    "ORDER_LOGISTICS": "order_logistics_agent",
    "AFTER_SALES": "after_sales_agent",
    "POLICY_FAQ": "policy_faq_agent",
}

_CATEGORY_HINTS: tuple[tuple[str, str], ...] = (
    ("降噪耳机与音频", "耳机|降噪|音箱|麦克风|耳放"),
    ("机械键盘与鼠标", "键盘|鼠标|键帽|轴体|鼠标垫"),
    ("显示器与桌面扩展", "显示器|扩展坞|支架|挂灯|增高架"),
    ("存储与移动电源", "硬盘|固态|u盘|存储卡|充电宝|移动电源|充电头|氮化镓"),
    ("智能配件与线材", "数据线|雷电|视频线|高清线|读卡器|接收器|收纳包"),
)


class ProviderFailureError(RuntimeError):
    """Raised when an online or injected LLM provider fails and triggers fallback."""


class ProviderTurnResult(BaseModel):
    """Structured decision returned by any LLMProvider implementation."""

    action_type: Literal["handoff", "tool_call", "final_reply"]
    target_agent: str | None = None
    tool_name: str | None = None
    tool_args: dict[str, Any] = Field(default_factory=dict)
    reply_text: str = ""
    degraded: bool = False
    provider_name: str
    latency_ms: int = Field(default=0, ge=0)
    asked_slots: list[str] = Field(default_factory=list)
    increment_followup: bool = False
    reset_followup: bool = False


class LLMProvider(Protocol):
    provider_name: str

    def complete_turn(
        self,
        *,
        agent_name: str,
        system_prompt: str,
        messages: list[dict[str, str]],
        tools_schema: list[dict[str, Any]],
        context_slots: dict[str, Any],
        tool_observations: list[dict[str, Any]],
        timeout_seconds: float,
    ) -> ProviderTurnResult: ...


def _cents_to_yuan(price_cents: int | None) -> str:
    if price_cents is None:
        return "未知"
    return f"¥{price_cents / 100:.2f}"


_MODEL_OR_BRAND_CUE_RE = re.compile(
    r"(?:声韵|极音|键匠|迅捷|视界|拓界|闪存|能核|线联|[A-Za-z][A-Za-z0-9-]{1,15})",
    re.IGNORECASE,
)
_PRODUCT_PHRASE_NOISE_RE = re.compile(
    r"(?:^|\s)*(?:请帮我|帮我|给我|请问|请|我想了解|想了解|想看|了解一下|了解|讲解一下|讲解|介绍一下|介绍|讲一下|查一下|看一下|看看|这款商品|这款|这个|的详细参数|详细参数|参数|规格|详情|怎么样|多少钱)(?:\s|$)*"
)


def _has_specific_product_name(user_msg: str) -> bool:
    return bool(_MODEL_OR_BRAND_CUE_RE.search(user_msg))


def _extract_product_keyword(user_msg: str) -> str:
    for kw in (
        "降噪耳机与音频类目",
        "降噪耳机与音频",
        "机械键盘与鼠标类目",
        "机械键盘与鼠标",
        "显示器与桌面扩展类目",
        "显示器与桌面扩展",
        "存储与移动电源类目",
        "存储与移动电源",
        "智能配件与线材类目",
        "智能配件与线材",
    ):
        if kw.lower() in user_msg.lower():
            return kw

    if _has_specific_product_name(user_msg):
        cleaned = _PRODUCT_PHRASE_NOISE_RE.sub("", user_msg).strip(" ，。！？?、")
        if len(cleaned) >= 2:
            return cleaned[:48]

    for kw in (
        "降噪耳机",
        "头戴式",
        "入耳式",
        "蓝牙耳机",
        "耳机",
        "机械键盘",
        "静音键盘",
        "键盘",
        "垂直鼠标",
        "游戏鼠标",
        "鼠标垫",
        "鼠标",
        "4K显示器",
        "电竞屏",
        "显示器支架",
        "显示器",
        "扩展坞",
        "挂灯",
        "固态硬盘",
        "移动硬盘",
        "存储卡",
        "U盘",
        "u盘",
        "移动电源",
        "充电宝",
        "氮化镓",
        "充电头",
        "读卡器",
        "接收器",
        "数据线",
        "雷电",
        "音箱",
        "麦克风",
        "耳放",
        "收纳包",
    ):
        if kw.lower() in user_msg.lower():
            return kw
    return user_msg.strip()[:32] or "数码"


def _extract_max_price_cents(user_msg: str) -> int | None:
    match = re.search(r"(\d{2,5})\s*(?:元|块)(?:以内|以下|左右)?", user_msg)
    if match:
        return int(match.group(1)) * 100
    return None


def _pick_best_product_item(user_msg: str, items: list[dict[str, Any]]) -> dict[str, Any]:
    """Select the most relevant product from search results based on user message."""
    if "最后一款" in user_msg:
        return items[-1]
    if "第二款" in user_msg and len(items) >= 2:
        return items[1]
    if "第三款" in user_msg and len(items) >= 3:
        return items[2]

    lowered = user_msg.lower()
    best_item = items[0]
    best_score = -1
    for item in items:
        name = str(item.get("name", ""))
        name_lower = name.lower()
        score = 0
        if name_lower and name_lower in lowered:
            score += 100
        for tok in re.findall(r"[a-z0-9]{2,}", name_lower):
            if tok in lowered:
                score += 40
        for ch in name_lower:
            if "\u4e00" <= ch <= "\u9fff" and ch in lowered:
                score += 1
        if score > best_score:
            best_score = score
            best_item = item
    return best_item


class DeterministicRuleProvider:
    """Zero-network deterministic provider driving all 5 agents for offline baseline & fallback."""

    provider_name: str = "DeterministicRuleProvider"

    def complete_turn(
        self,
        *,
        agent_name: str,
        system_prompt: str,
        messages: list[dict[str, str]],
        tools_schema: list[dict[str, Any]],
        context_slots: dict[str, Any],
        tool_observations: list[dict[str, Any]],
        timeout_seconds: float,
    ) -> ProviderTurnResult:
        t0 = time.perf_counter()
        user_msg = ""
        for msg in reversed(messages):
            if msg.get("role") == "user":
                user_msg = msg.get("content", "")
                break

        ctx = ConversationContext.model_validate(context_slots)
        expected_intent = infer_intent_from_message(user_msg, ctx)
        expected_specialist = _INTENT_TO_AGENT.get(expected_intent)

        def _elapsed() -> int:
            return max(0, int((time.perf_counter() - t0) * 1000))

        # 1. Triage agent routing & general greeting/clarification
        if agent_name == "triage_agent":
            if expected_specialist:
                return ProviderTurnResult(
                    action_type="handoff",
                    target_agent=expected_specialist,
                    provider_name=self.provider_name,
                    latency_ms=_elapsed(),
                )
            return ProviderTurnResult(
                action_type="final_reply",
                reply_text=(
                    "您好！我是数码影音与电脑外设自营店客服助手。"
                    "请问您想咨询哪款商品（如降噪耳机、机械键盘、显示器），还是查询订单物流、申请售后或了解店铺政策？"
                ),
                provider_name=self.provider_name,
                latency_ms=_elapsed(),
            )

        # 2. Cross-domain handoff back to triage_agent when intent shifted
        if expected_specialist and expected_specialist != agent_name:
            return ProviderTurnResult(
                action_type="handoff",
                target_agent="triage_agent",
                provider_name=self.provider_name,
                latency_ms=_elapsed(),
            )

        # 3. Specialist execution
        if agent_name == "product_agent":
            return self._run_product_agent(user_msg, ctx, tool_observations, _elapsed())

        if agent_name == "order_logistics_agent":
            return self._run_order_agent(user_msg, ctx, tool_observations, _elapsed())

        if agent_name == "after_sales_agent":
            return self._run_after_sales_agent(
                user_msg,
                ctx,
                tool_observations,
                _elapsed(),
                has_raw_contact=bool(context_slots.get("_has_transient_raw_contact", True)),
            )

        if agent_name == "policy_faq_agent":
            return self._run_faq_agent(user_msg, tool_observations, _elapsed())

        return ProviderTurnResult(
            action_type="final_reply",
            reply_text="抱歉，当前暂无法处理该请求，请稍后重试或联系人工客服。",
            provider_name=self.provider_name,
            latency_ms=_elapsed(),
        )

    def _run_product_agent(
        self,
        user_msg: str,
        ctx: ConversationContext,
        observations: list[dict[str, Any]],
        latency_ms: int,
    ) -> ProviderTurnResult:
        detail_obs = next(
            (
                o
                for o in reversed(observations)
                if o["tool_name"] == "get_product_detail"
                and o.get("output", {}).get("error_code") != "TOOL_VALIDATION_ERROR"
            ),
            None,
        )
        search_obs = next(
            (
                o
                for o in reversed(observations)
                if o["tool_name"] == "search_products"
                and o.get("output", {}).get("error_code") != "TOOL_VALIDATION_ERROR"
            ),
            None,
        )

        wants_detail = any(
            k in user_msg
            for k in ("详细", "规格", "参数", "库存", "详情", "第一款", "第二款", "第三款", "最后一款", "讲解", "介绍")
        )
        explicit_sku_in_msg = bool(re.search(r"\bSKU-[A-Z0-9-]{4,20}\b", user_msg, re.IGNORECASE))
        if detail_obs is None and wants_detail and not explicit_sku_in_msg and ctx.recent_products:
            has_ordinal = any(k in user_msg for k in ("第一款", "第二款", "第三款", "最后一款"))
            chosen_recent = _pick_best_product_item(user_msg, ctx.recent_products)
            lowered_msg = user_msg.lower()
            name_lower = str(chosen_recent.get("name", "")).lower()
            matched_recent = bool(
                (name_lower and name_lower in lowered_msg)
                or any(tok in lowered_msg for tok in re.findall(r"[a-z0-9]{2,}", name_lower))
            )
            if has_ordinal or matched_recent:
                return ProviderTurnResult(
                    action_type="tool_call",
                    tool_name="get_product_detail",
                    tool_args={"sku_id": chosen_recent["sku_id"]},
                    provider_name=self.provider_name,
                    latency_ms=latency_ms,
                )
        use_ctx_sku = bool(
            ctx.active_sku_id
            and (explicit_sku_in_msg or not _has_specific_product_name(user_msg))
            and (wants_detail or search_obs is None)
        )
        if detail_obs is None and use_ctx_sku:
            return ProviderTurnResult(
                action_type="tool_call",
                tool_name="get_product_detail",
                tool_args={"sku_id": ctx.active_sku_id},
                provider_name=self.provider_name,
                latency_ms=latency_ms,
            )

        if detail_obs is None and search_obs is not None and wants_detail:
            items = search_obs["output"].get("items", [])
            if items:
                chosen = _pick_best_product_item(user_msg, items)
                return ProviderTurnResult(
                    action_type="tool_call",
                    tool_name="get_product_detail",
                    tool_args={"sku_id": chosen["sku_id"]},
                    provider_name=self.provider_name,
                    latency_ms=latency_ms,
                )

        if search_obs is None and detail_obs is None:
            kw = _extract_product_keyword(user_msg)
            max_price_cents = _extract_max_price_cents(user_msg)
            args: dict[str, Any] = {"keyword": kw, "limit": 5}
            if max_price_cents is not None:
                args["max_price_cents"] = max_price_cents
            return ProviderTurnResult(
                action_type="tool_call",
                tool_name="search_products",
                tool_args=args,
                provider_name=self.provider_name,
                latency_ms=latency_ms,
            )

        parts: list[str] = []
        is_browse_query = any(
            k in user_msg for k in ("有哪些", "推荐", "对比", "第一款", "第二款", "第三款", "类目", "分类")
        )
        if search_obs is not None and (detail_obs is None or is_browse_query):
            items = search_obs["output"].get("items", [])
            if not items:
                parts.append("暂未检索到符合条件的在售商品，您可以换个关键词或放宽预算再试试。")
            else:
                lines = ["为您找到以下店内商品："]
                for idx, item in enumerate(items[:3], start=1):
                    stock_text = f"有货({item['stock_qty']}件)" if item["is_available"] else "暂时缺货"
                    lines.append(
                        f"{idx}. {item['name']}（{item['sku_id']}）- {_cents_to_yuan(item['price_cents'])}，{stock_text}"
                    )
                parts.append("\n".join(lines))

        if detail_obs is not None:
            d = detail_obs["output"]
            if not d.get("found"):
                parts.append(f"未查询到商品 {d.get('sku_id')} 的在售信息。")
            else:
                stock_n = int(d.get("stock_qty") or 0)
                stock_state = f"现货 {stock_n} 件" if stock_n > 0 else "暂时缺货"
                detail_lines = [
                    f"【{d['name']} ({d['sku_id']})】",
                    f"- 售价与库存：{_cents_to_yuan(d.get('price_cents'))}（{stock_state}）",
                ]
                if d.get("highlights"):
                    detail_lines.append(f"- 核心亮点：{d['highlights']}")
                specs = d.get("specs") or {}
                if specs:
                    specs_str = "、".join(f"{k}: {v}" for k, v in specs.items())
                    detail_lines.append(f"- 核心规格：{specs_str}")
                detail_lines.append(
                    f"- 售后政策：质保 {d.get('warranty_days')} 天，{d.get('return_policy_tag')}。"
                )
                parts.append("\n".join(detail_lines))

        return ProviderTurnResult(
            action_type="final_reply",
            reply_text="\n".join(parts),
            provider_name=self.provider_name,
            latency_ms=latency_ms,
            reset_followup=True,
        )

    def _run_order_agent(
        self,
        user_msg: str,
        ctx: ConversationContext,
        observations: list[dict[str, Any]],
        latency_ms: int,
    ) -> ProviderTurnResult:
        missing: list[str] = []
        if not ctx.active_order_no:
            missing.append("active_order_no")
        if not ctx.phone_last4:
            missing.append("phone_last4")

        if missing:
            if ctx.followup_turns >= _MAX_FOLLOWUP_TURNS:
                return ProviderTurnResult(
                    action_type="final_reply",
                    reply_text=(
                        "抱歉，由于仍缺少核验所需的订单号或手机尾号后4位，无法继续查询。"
                        "您可核对订单详情页后重新输入，或联系人工客服协助处理。"
                    ),
                    provider_name=self.provider_name,
                    latency_ms=latency_ms,
                    reset_followup=True,
                )
            prompts = []
            if "active_order_no" in missing:
                prompts.append("您的订单号（如 ORD20261101001）")
            if "phone_last4" in missing:
                prompts.append("收件人手机号后 4 位")
            return ProviderTurnResult(
                action_type="final_reply",
                reply_text=f"为了保护您的订单隐私，请补充提供{'和'.join(prompts[:_MAX_FOLLOWUP_QUESTIONS])}，我立即为您查询。",
                provider_name=self.provider_name,
                latency_ms=latency_ms,
                asked_slots=missing[:_MAX_FOLLOWUP_QUESTIONS],
                increment_followup=True,
            )

        wants_logistics = any(k in user_msg for k in ("物流", "快递", "到哪", "运单", "派送", "发货了吗"))
        order_obs = next((o for o in reversed(observations) if o["tool_name"] == "lookup_order"), None)
        trace_obs = next((o for o in reversed(observations) if o["tool_name"] == "get_logistics_trace"), None)

        if wants_logistics and trace_obs is None:
            return ProviderTurnResult(
                action_type="tool_call",
                tool_name="get_logistics_trace",
                tool_args={"order_no": ctx.active_order_no, "phone_last4": ctx.phone_last4},
                provider_name=self.provider_name,
                latency_ms=latency_ms,
            )

        if not wants_logistics and order_obs is None:
            return ProviderTurnResult(
                action_type="tool_call",
                tool_name="lookup_order",
                tool_args={"order_no": ctx.active_order_no, "phone_last4": ctx.phone_last4},
                provider_name=self.provider_name,
                latency_ms=latency_ms,
            )

        if trace_obs is not None:
            t = trace_obs["output"]
            if not t.get("verified"):
                return ProviderTurnResult(
                    action_type="final_reply",
                    reply_text="未查询到匹配订单或手机号后四位核验未通过，请核对订单号与尾号后重试。",
                    provider_name=self.provider_name,
                    latency_ms=latency_ms,
                    reset_followup=True,
                )
            if t.get("error_code") == "NOT_SHIPPED":
                return ProviderTurnResult(
                    action_type="final_reply",
                    reply_text=f"订单 {t['order_no']} 当前状态为 {t['current_status']}，暂未生成物流运单记录。",
                    provider_name=self.provider_name,
                    latency_ms=latency_ms,
                    reset_followup=True,
                )
            nodes = t.get("nodes", [])
            latest = nodes[-1] if nodes else None
            latest_str = f"最新动态：{latest['timestamp']} [{latest['location']}] {latest['description']}" if latest else ""
            return ProviderTurnResult(
                action_type="final_reply",
                reply_text=(
                    f"订单 {t['order_no']}（{t.get('logistics_company')}，运单号 {t.get('tracking_no')}），"
                    f"当前状态 {t.get('current_status')}。{latest_str}"
                ),
                provider_name=self.provider_name,
                latency_ms=latency_ms,
                reset_followup=True,
            )

        assert order_obs is not None
        o = order_obs["output"]
        if not o.get("verified"):
            return ProviderTurnResult(
                action_type="final_reply",
                reply_text="未查询到匹配订单或手机号后四位核验未通过，请核对订单号与尾号后重试。",
                provider_name=self.provider_name,
                latency_ms=latency_ms,
                reset_followup=True,
            )
        items_desc = "、".join(f"{i['name']} x{i['quantity']}" for i in o.get("items", []))
        return ProviderTurnResult(
            action_type="final_reply",
            reply_text=(
                f"订单 {o['order_no']} 当前状态：{o['status']}，实付金额 {_cents_to_yuan(o.get('total_cents'))}，"
                f"包含商品：{items_desc}。"
            ),
            provider_name=self.provider_name,
            latency_ms=latency_ms,
            reset_followup=True,
        )

    def _run_after_sales_agent(
        self,
        user_msg: str,
        ctx: ConversationContext,
        observations: list[dict[str, Any]],
        latency_ms: int,
        *,
        has_raw_contact: bool = True,
    ) -> ProviderTurnResult:
        ticket_match = re.search(r"\b(TKT\d{8,14})\b", user_msg, re.IGNORECASE)
        wants_query = bool(
            ticket_match
            or any(k in user_msg for k in ("工单进度", "售后进度", "审核结果", "查工单", "工单状态"))
        )

        if wants_query:
            if not ctx.phone_last4:
                return ProviderTurnResult(
                    action_type="final_reply",
                    reply_text="查询售后工单进度需要核验您的手机号后 4 位，请补充提供。",
                    provider_name=self.provider_name,
                    latency_ms=latency_ms,
                    asked_slots=["phone_last4"],
                    increment_followup=True,
                )
            q_obs = next((o for o in reversed(observations) if o["tool_name"] == "query_ticket_status"), None)
            if q_obs is None:
                args: dict[str, Any] = {"phone_last4": ctx.phone_last4}
                if ticket_match:
                    args["ticket_no"] = ticket_match.group(1).upper()
                elif ctx.active_order_no:
                    args["order_no"] = ctx.active_order_no
                return ProviderTurnResult(
                    action_type="tool_call",
                    tool_name="query_ticket_status",
                    tool_args=args,
                    provider_name=self.provider_name,
                    latency_ms=latency_ms,
                )
            out = q_obs["output"]
            if not out.get("verified") or not out.get("tickets"):
                return ProviderTurnResult(
                    action_type="final_reply",
                    reply_text="未查询到匹配工单或手机尾号核验未通过，请核对后重试。",
                    provider_name=self.provider_name,
                    latency_ms=latency_ms,
                    reset_followup=True,
                )
            first = out["tickets"][0]
            note = f"（运营备注：{first['operator_note']}）" if first.get("operator_note") else ""
            return ProviderTurnResult(
                action_type="final_reply",
                reply_text=f"工单 {first['ticket_no']}（订单 {first['order_no']}，类型 {first['ticket_type']}）当前状态为 {first['status']}{note}。",
                provider_name=self.provider_name,
                latency_ms=latency_ms,
                reset_followup=True,
            )

        # Creating a PENDING_REVIEW service ticket
        create_obs = next((o for o in reversed(observations) if o["tool_name"] == "create_service_ticket"), None)
        if create_obs is not None:
            res = create_obs["output"]
            if not res.get("created"):
                return ProviderTurnResult(
                    action_type="final_reply",
                    reply_text="未查询到匹配订单或手机号后四位核验未通过，无法创建售后工单，请核对订单号与尾号。",
                    provider_name=self.provider_name,
                    latency_ms=latency_ms,
                    reset_followup=True,
                )
            return ProviderTurnResult(
                action_type="final_reply",
                reply_text=(
                    f"已为您登记售后工单 {res['ticket_no']}（订单 {res['order_no']}，类型 {res['ticket_type']}），"
                    f"当前状态为 PENDING_REVIEW（待运营人工审核），联系凭据 {res['contact_masked']}。"
                    "系统不会擅自扣款或改单，运营审核后将第一时间通知您。"
                ),
                provider_name=self.provider_name,
                latency_ms=latency_ms,
                reset_followup=True,
            )

        # Ticket already created in this conversation: confirmations must not create a duplicate
        if ctx.ticket_submission_state == "CREATED" and ctx.last_created_ticket_no:
            return ProviderTurnResult(
                action_type="final_reply",
                reply_text=(
                    f"您的售后工单 {ctx.last_created_ticket_no}（订单 {ctx.last_created_ticket_order_no}，"
                    f"类型 {ctx.last_created_ticket_type}）已登记成功，当前状态为 "
                    f"{ctx.last_created_ticket_status or 'PENDING_REVIEW'}（待运营人工审核），"
                    f"联系凭据 {ctx.last_created_ticket_contact_masked or ctx.contact_info or '已脱敏'}，"
                    "无需重复提交。如需查询审核进度或为其他订单新建售后，请提供对应订单号。"
                ),
                provider_name=self.provider_name,
                latency_ms=latency_ms,
                reset_followup=True,
            )

        # Ordered missing slot check (at most 2 questions per turn, max 4 followup turns)
        missing: list[str] = []
        if not ctx.active_order_no:
            missing.append("active_order_no")
        if not ctx.phone_last4:
            missing.append("phone_last4")
        if not ctx.ticket_type:
            missing.append("ticket_type")
        if not ctx.issue_summary:
            missing.append("issue_summary")
        # A masked contact on the blackboard can never be submitted: raw contact must be re-provided
        if not ctx.contact_info or not has_raw_contact:
            missing.append("contact_info")

        if missing:
            if ctx.followup_turns >= _MAX_FOLLOWUP_TURNS:
                return ProviderTurnResult(
                    action_type="final_reply",
                    reply_text=(
                        "抱歉，由于多次补充后仍缺少创建售后工单所需的必要信息（订单号、手机尾号、售后问题或联系方式），"
                        "为避免打扰您，请点击界面“转人工客服”或整理完整信息后重新发起。"
                    ),
                    provider_name=self.provider_name,
                    latency_ms=latency_ms,
                    reset_followup=True,
                )
            ask_now = missing[:_MAX_FOLLOWUP_QUESTIONS]
            labels = {
                "active_order_no": "订单号（如 ORD20261101002）",
                "phone_last4": "收件人手机尾号后4位",
                "ticket_type": "售后类型（退货/换货/催发货/开票/投诉）",
                "issue_summary": "具体售后原因说明",
                "contact_info": "接收审核通知的11位手机号或邮箱",
            }
            ask_text = "、".join(labels[s] for s in ask_now)
            return ProviderTurnResult(
                action_type="final_reply",
                reply_text=f"好的，我来为您登记售后工单并提交运营人工审核。请补充提供：{ask_text}。",
                provider_name=self.provider_name,
                latency_ms=latency_ms,
                asked_slots=ask_now,
                increment_followup=True,
            )

        return ProviderTurnResult(
            action_type="tool_call",
            tool_name="create_service_ticket",
            tool_args={
                "order_no": ctx.active_order_no,
                "phone_last4": ctx.phone_last4,
                "ticket_type": ctx.ticket_type,
                "description": ctx.issue_summary,
                "contact": "__USE_TRANSIENT_OR_MASKED__",
            },
            provider_name=self.provider_name,
            latency_ms=latency_ms,
        )

    def _run_faq_agent(
        self,
        user_msg: str,
        observations: list[dict[str, Any]],
        latency_ms: int,
    ) -> ProviderTurnResult:
        faq_obs = next((o for o in reversed(observations) if o["tool_name"] == "search_policy_faq"), None)
        if faq_obs is None:
            return ProviderTurnResult(
                action_type="tool_call",
                tool_name="search_policy_faq",
                tool_args={"query": user_msg[:200], "top_k": 3},
                provider_name=self.provider_name,
                latency_ms=latency_ms,
            )

        out = faq_obs["output"]
        if not out.get("confident") or not out.get("hits"):
            return ProviderTurnResult(
                action_type="final_reply",
                reply_text=build_honest_refusal_response(),
                provider_name=self.provider_name,
                latency_ms=latency_ms,
                reset_followup=True,
            )

        top = out["hits"][0]
        return ProviderTurnResult(
            action_type="final_reply",
            reply_text=f"根据店铺政策《{top['title']}》：{top['content']} [FAQ:{top['doc_id']}]",
            provider_name=self.provider_name,
            latency_ms=latency_ms,
            reset_followup=True,
        )


_TOOL_ARG_HINTS: dict[str, str] = {
    "search_products": "search_products(keyword: str, max_price_cents?: int, limit?: int=5)",
    "get_product_detail": "get_product_detail(sku_id: str, 必须为 SKU-XXX 格式编号；可从槽位 recent_products 获取，若未知请先调 search_products，严禁传中文商品名)",
    "lookup_order": "lookup_order(order_no: str, phone_last4: str)",
    "get_logistics_trace": "get_logistics_trace(order_no: str, phone_last4: str)",
    "create_service_ticket": "create_service_ticket(order_no: str, phone_last4: str, ticket_type: 'RETURN'|'EXCHANGE'|'URGE_SHIPPING'|'INVOICE'|'COMPLAINT', description: str, contact: '__USE_TRANSIENT_OR_MASKED__')",
    "query_ticket_status": "query_ticket_status(phone_last4: str, ticket_no?: str, order_no?: str)",
    "search_policy_faq": "search_policy_faq(query: str, top_k?: int=3)",
}


def _extract_json_object(raw_content: str) -> dict[str, Any]:
    """Parse JSON from raw or markdown-fenced model output and normalize null fields."""
    text = raw_content.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text).strip()
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start == -1 or end <= start:
            raise
        parsed = json.loads(text[start : end + 1])
    if not isinstance(parsed, dict):
        raise ValueError("Model response JSON must be an object")
    if parsed.get("tool_args") is None:
        parsed["tool_args"] = {}
    if parsed.get("reply_text") is None:
        parsed["reply_text"] = ""
    return parsed


class OpenAICompatibleProvider:
    """Online OpenAI-compatible ChatCompletions provider with bounded timeout <=15s & retries <=2."""

    provider_name: str = "OpenAICompatibleProvider"

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout_seconds: float = 12.0,
        max_retries: int = 2,
    ) -> None:
        if timeout_seconds > 15.0:
            raise ValueError("timeout_seconds must be <= 15.0")
        if max_retries > 2:
            raise ValueError("max_retries must be <= 2")
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._model = model
        self._timeout_seconds = timeout_seconds
        self._max_retries = max_retries

    def complete_turn(
        self,
        *,
        agent_name: str,
        system_prompt: str,
        messages: list[dict[str, str]],
        tools_schema: list[dict[str, Any]],
        context_slots: dict[str, Any],
        tool_observations: list[dict[str, Any]],
        timeout_seconds: float,
    ) -> ProviderTurnResult:
        if not self._api_key:
            raise ProviderFailureError("LLM_API_KEY is empty for online mode")

        effective_timeout = min(float(timeout_seconds), self._timeout_seconds, 15.0)
        agent_def = AGENT_REGISTRY[agent_name]
        safe_slots = {k: v for k, v in context_slots.items() if not str(k).startswith("_")}
        tool_hints = [_TOOL_ARG_HINTS[t] for t in sorted(agent_def.allowed_tools) if t in _TOOL_ARG_HINTS]
        has_val_err = bool(
            tool_observations
            and isinstance(tool_observations[-1].get("output"), dict)
            and tool_observations[-1]["output"].get("error_code") == "TOOL_VALIDATION_ERROR"
        )
        latest_user = next(
            (m.get("content", "") for m in reversed(messages) if m.get("role") == "user"),
            "",
        )
        wants_compare = agent_name == "product_agent" and any(
            k in latest_user for k in ("对比", "比较", "差异", "区别", "哪款好")
        )
        detail_calls = sum(
            1
            for o in tool_observations
            if o.get("tool_name") == "get_product_detail"
            and isinstance(o.get("output"), dict)
            and o["output"].get("error_code") != "TOOL_VALIDATION_ERROR"
        )
        obs_rule = ""
        if has_val_err:
            obs_rule = (
                "上一次工具参数校验失败，请根据 hint 修正参数或先调用 search_products 获取正确 sku_id，不要直接放弃回答。\n"
            )
        elif tool_observations:
            if wants_compare and detail_calls < 2 and len(tool_observations) < 3:
                obs_rule = (
                    "重要规则：1）严禁编造或推测任何未在工具结果中出现的商品参数（如防水等级、续航、降噪深度等）；"
                    "工具未标注的参数必须明确说明“商品参数未标注”。\n"
                    "2）当前为多款对比请求，若第 2 款商品详情尚未获取，请先调用 get_product_detail 获取第 2 款参数；"
                    "一旦收集齐两款信息，立即输出 action_type=\"final_reply\" 一次性完整对比，不要让用户回复“继续”。\n"
                )
            else:
                obs_rule = (
                    "重要规则：1）禁止再调用任何工具！请立即输出 action_type=\"final_reply\"，用中文基于已获得的工具结果一次性完整回答用户，不要跳回 triage_agent。\n"
                    "2）严禁编造或推测任何未在工具结果中出现的商品参数（如防水等级、续航、降噪深度等）；工具未标注的参数必须明确说明“商品参数未标注”。\n"
                    "3）若当前为 product_agent 且向用户推荐商品，请在回复中保留每款商品的 SKU 编号（如 SKU-AUD-003）。\n"
                )
        instruction = (
            f"{system_prompt}\n"
            f"当前Agent={agent_name}，允许工具={sorted(agent_def.allowed_tools)}，"
            f"允许Handoff={sorted(agent_def.allowed_handoffs)}。\n"
            + (f"工具参数签名={'; '.join(tool_hints)}。\n" if tool_hints else "")
            + f"当前脱敏上下文槽位={json.dumps(safe_slots, ensure_ascii=False)}。\n"
            + f"已获得工具结果={json.dumps(tool_observations, ensure_ascii=False)}。\n"
            + obs_rule
            + "请严格仅输出如下JSON对象：{\"action_type\":\"handoff|tool_call|final_reply\","
            "\"target_agent\":null,\"tool_name\":null,\"tool_args\":{},\"reply_text\":\"\"}。"
        )
        payload = {
            "model": self._model,
            "temperature": 0.1,
            "max_tokens": 480,
            "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": instruction}, *messages],
        }
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }

        t0 = time.perf_counter()
        last_exc: Exception | None = None
        for attempt in range(self._max_retries + 1):
            try:
                with httpx.Client(timeout=effective_timeout) as client:
                    resp = client.post(
                        f"{self._base_url}/chat/completions",
                        headers=headers,
                        json=payload,
                    )
                if resp.status_code in (400, 401, 403):
                    raise ProviderFailureError(f"Non-retryable HTTP {resp.status_code}")
                if resp.status_code == 429 or resp.status_code >= 500:
                    raise ProviderFailureError(f"Transient HTTP {resp.status_code}")
                resp.raise_for_status()
                body = resp.json()
                raw_content = body["choices"][0]["message"]["content"]
                parsed = _extract_json_object(raw_content)
                result = ProviderTurnResult.model_validate(
                    {
                        **parsed,
                        "provider_name": self.provider_name,
                        "latency_ms": max(0, int((time.perf_counter() - t0) * 1000)),
                    }
                )
                return result
            except (httpx.TimeoutException, httpx.TransportError, ProviderFailureError, json.JSONDecodeError, KeyError, ValueError) as exc:
                last_exc = exc
                if isinstance(exc, ProviderFailureError) and "Non-retryable" in str(exc):
                    break
                if attempt >= self._max_retries:
                    break
        raise ProviderFailureError(f"Online provider failed after retries: {last_exc}")


class FaultInjectedProvider:
    """In-process fault-injection provider for AC-06 offline fallback verification (0 network calls)."""

    provider_name: str = "FaultInjectedProvider"

    def __init__(self, *, fault_reason: str = "simulated_timeout") -> None:
        self._fault_reason = fault_reason

    def complete_turn(
        self,
        *,
        agent_name: str,
        system_prompt: str,
        messages: list[dict[str, str]],
        tools_schema: list[dict[str, Any]],
        context_slots: dict[str, Any],
        tool_observations: list[dict[str, Any]],
        timeout_seconds: float,
    ) -> ProviderTurnResult:
        raise ProviderFailureError(f"Injected offline fault: {self._fault_reason}")

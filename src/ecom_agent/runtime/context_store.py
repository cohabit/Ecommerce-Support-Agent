"""8-slot ConversationContext blackboard, sliding window, and explicit overwrite/negation."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field

from ecom_agent.tools.validator import TicketType, mask_contact

PendingIntent = Literal["NONE", "PRODUCT", "ORDER_LOGISTICS", "AFTER_SALES", "POLICY_FAQ"]

_ORDER_NO_RE = re.compile(r"\b(ORD\d{8,12})\b", re.IGNORECASE)
_SKU_ID_RE = re.compile(r"\b(SKU-[A-Z0-9-]{4,20})\b", re.IGNORECASE)
_TICKET_NO_RE = re.compile(r"\b(TKT\d{8,14})\b", re.IGNORECASE)
_MOBILE_RE = re.compile(r"(?<!\d)(1[3-9]\d{9})(?!\d)")
_EMAIL_RE = re.compile(r"([\w.+-]+@[\w-]+\.[\w.-]+)")
_EXPLICIT_PHONE_LAST4_RE = re.compile(
    r"(?:手机(?:号)?(?:后四位|尾号)|尾号|后四位)\s*(?:改成|改为|是|为|:|：)?\s*(\d{4})(?!\d)"
)
_STANDALONE_4_DIGITS_RE = re.compile(r"^\s*(\d{4})\s*$")
_CUSTOMER_NAME_RE = re.compile(r"(?:我叫|我是|姓名(?:是|为)?)\s*([\u4e00-\u9fff]{2,5})")

_AMBIGUOUS_ORDER_NEGATION_RE = re.compile(
    r"(?:不是这个订单|订单号(?:好像)?不对|订单号(?:好像)?不是这个|记错订单了)"
)
_INTENT_CANCEL_AFTER_SALES_RE = re.compile(r"(?:算了不退了|不退货了|不换货了|取消售后)")
_INTENT_CANCEL_PRODUCT_RE = re.compile(r"(?:不看这款了|不买这款了|换个商品)")
_TICKET_CONFIRM_RE = re.compile(
    r"^\s*(?:确认(?:申请)?(?:退货|换货|开票|催发货|投诉)?|好的?|谢谢|多谢|明白|知道了|就这个|是的|对的|提交吧|可以|行)[!！。，,.\s]*$"
)

TicketSubmissionState = Literal["IDLE", "COLLECTING", "CREATED"]


class SlotAuditEntry(BaseModel):
    """Audit trail entry for every slot change on the blackboard."""

    turn_id: int
    slot_name: str
    old_value: str | None = None
    new_value: str | None = None
    reason: Literal["extract", "overwrite", "clear", "reset"]
    timestamp: str


class ConversationContext(BaseModel):
    """Authoritative 8-slot context blackboard + 3 bounded orchestration controls."""

    customer_name: str | None = Field(default=None, min_length=1, max_length=50)
    phone_last4: str | None = Field(default=None, pattern=r"^\d{4}$")
    active_order_no: str | None = Field(default=None, pattern=r"^ORD\d{8,12}$")
    active_sku_id: str | None = Field(default=None, pattern=r"^SKU-[A-Z0-9-]{4,20}$")
    pending_intent: PendingIntent = "NONE"
    ticket_type: TicketType | None = None
    issue_summary: str | None = Field(default=None, max_length=300)
    contact_info: str | None = None

    followup_turns: int = Field(default=0, ge=0)
    asked_slots: list[str] = Field(default_factory=list)
    slot_audit_log: list[SlotAuditEntry] = Field(default_factory=list)

    # Auxiliary control fields (NOT part of the 8 core business slots).
    ticket_submission_state: TicketSubmissionState = "IDLE"
    last_created_ticket_no: str | None = None
    last_created_ticket_order_no: str | None = None
    last_created_ticket_type: TicketType | None = None
    last_created_ticket_status: str | None = None
    last_created_ticket_contact_masked: str | None = None
    recent_products: list[dict[str, str]] = Field(default_factory=list)

    def created_ticket_summary(self) -> dict[str, Any] | None:
        """Masked summary of the most recently created ticket in this conversation."""
        if not self.last_created_ticket_no:
            return None
        return {
            "ticket_no": self.last_created_ticket_no,
            "order_no": self.last_created_ticket_order_no,
            "ticket_type": self.last_created_ticket_type,
            "status": self.last_created_ticket_status or "PENDING_REVIEW",
            "contact_masked": self.last_created_ticket_contact_masked,
        }

    def eight_slots_dict(self) -> dict[str, str | None]:
        return {
            "customer_name": self.customer_name,
            "phone_last4": self.phone_last4,
            "active_order_no": self.active_order_no,
            "active_sku_id": self.active_sku_id,
            "pending_intent": self.pending_intent,
            "ticket_type": self.ticket_type,
            "issue_summary": self.issue_summary,
            "contact_info": self.contact_info,
        }


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _record_slot_change(
    ctx: ConversationContext,
    *,
    turn_id: int,
    slot_name: str,
    new_value: str | None,
    reason: Literal["extract", "overwrite", "clear", "reset"],
) -> bool:
    old_value = getattr(ctx, slot_name)
    if old_value == new_value:
        return False
    setattr(ctx, slot_name, new_value)
    ctx.slot_audit_log.append(
        SlotAuditEntry(
            turn_id=turn_id,
            slot_name=slot_name,
            old_value=str(old_value) if old_value is not None else None,
            new_value=str(new_value) if new_value is not None else None,
            reason=reason,
            timestamp=_now_iso(),
        )
    )
    return True


def infer_ticket_type_from_message(message: str) -> TicketType | None:
    """Detect explicit ticket_type, respecting negation/replacement phrases."""
    cleaned = re.sub(
        r"(?:不是|不要|别)\s*(?:申请)?\s*(?:退货|退款|退钱|换货|换新|催发货|催单|开票|开发票|发票|投诉|价保|退差价)",
        "",
        message,
    )
    replacement = re.search(
        r"(?:改为|改成|我要|想申请|申请)\s*(退货|退款|退钱|换货|换新|催发货|还没发|一直没发|开票|发票|投诉|价保|退差价)",
        cleaned,
    )
    target_text = replacement.group(1) if replacement else cleaned

    if any(k in target_text for k in ("换货", "换新")):
        return "EXCHANGE"
    if any(k in target_text for k in ("催发货", "催单", "还没发", "一直没发", "未发货")):
        return "URGE_SHIPPING"
    if any(k in target_text for k in ("开票", "开发票", "补开", "重开", "专票", "普票", "发票")):
        if any(k in message for k in ("申请", "我要", "帮我", "开", "补开", "重开", "改")):
            return "INVOICE"
    if any(k in target_text for k in ("投诉", "差评", "态度", "价保", "退差价")):
        return "COMPLAINT"
    if any(k in target_text for k in ("退货", "退款", "退钱", "退掉")):
        return "RETURN"
    return None


def infer_intent_from_message(
    message: str,
    ctx: ConversationContext,
) -> PendingIntent:
    """Deterministic intent classifier across the 4 business domains."""
    text = message.strip()
    lowered = text.lower()

    # 1. Explicit after-sales / ticket queries
    if _TICKET_NO_RE.search(text) or any(
        k in text for k in ("工单进度", "售后进度", "审核结果", "查工单", "工单状态")
    ):
        return "AFTER_SALES"

    inferred_ticket = infer_ticket_type_from_message(text)
    if inferred_ticket is not None:
        # Distinguish pure policy inquiry vs actual after-sales request on an order
        policy_question_markers = (
            "政策",
            "规则",
            "支持七天",
            "无理由吗",
            "可以吗",
            "拆封后",
            "吗？",
            "多少钱",
            "怎么算",
            "谁承担",
            "多久到账",
            "能退吗",
            "还能退吗",
            "能开专票吗",
            "需要什么资料",
        )
        has_order_or_action = bool(
            _ORDER_NO_RE.search(text)
            or any(k in text for k in ("我要", "帮我申请", "申请", "给我开", "帮我建", "催一下", "破损", "划痕", "卡涩"))
        )
        if not has_order_or_action and any(m in text for m in policy_question_markers):
            return "POLICY_FAQ"
        return "AFTER_SALES"

    # 2. Policy FAQ queries
    if any(
        k in lowered
        for k in (
            "政策",
            "规则",
            "七天无理由",
            "7天无理由",
            "运费险",
            "包邮",
            "邮费",
            "保修",
            "质保",
            "延保",
            "以换代修",
            "坏点",
            "截单",
            "几点发",
            "什么时候发",
            "满减",
            "优惠券",
            "积分",
            "怎么开发票",
            "电子发票",
            "专票",
            "价保",
            "拒收",
            "锂电池",
            "无理由退",
            "还能退",
            "能退吗",
            "退换吗",
        )
    ):
        return "POLICY_FAQ"

    # 3. Order & logistics queries
    if (
        any(
            k in lowered
            for k in (
                "物流",
                "快递",
                "到哪",
                "发货了吗",
                "查单",
                "查订单",
                "查一下订单",
                "订单状态",
                "运单",
                "派送",
                "改查",
            )
        )
        or _ORDER_NO_RE.search(text)
    ):
        if ctx.pending_intent == "AFTER_SALES" and _ORDER_NO_RE.search(text) and "改查" not in text and "物流" not in text:
            return "AFTER_SALES"
        return "ORDER_LOGISTICS"

    if ctx.pending_intent == "AFTER_SALES":
        explicit_shopping_signals = (
            "推荐",
            "选购",
            "预算",
            "多少钱",
            "现货",
            "库存",
            "参数",
            "规格",
            "买一款",
            "换个商品",
        )
        defect_signals = (
            "划痕",
            "破损",
            "坏点",
            "卡涩",
            "失灵",
            "故障",
            "噪音",
            "充不上电",
            "漏发",
            "发错",
            "坏了",
        )
        if (
            not _SKU_ID_RE.search(text)
            and not any(s in lowered for s in explicit_shopping_signals)
            and (any(d in text for d in defect_signals) or "issue_summary" in ctx.asked_slots)
        ):
            return "AFTER_SALES"

    # 4. Product catalog / recommendation queries
    if _SKU_ID_RE.search(text) or any(
        k in lowered
        for k in (
            "推荐",
            "选购",
            "买",
            "预算",
            "现货",
            "库存",
            "参数",
            "规格",
            "多少钱",
            "耳机",
            "键盘",
            "鼠标",
            "显示器",
            "扩展坞",
            "固态硬盘",
            "移动电源",
            "充电宝",
            "充电头",
            "数据线",
            "读卡器",
            "音箱",
            "麦克风",
        )
    ):
        return "PRODUCT"

    # 5. Active slot-filling continuation (e.g., user just replies "4321" or phone/email)
    if ctx.pending_intent != "NONE":
        return ctx.pending_intent

    return "NONE"


def extract_and_update_context(
    context: ConversationContext,
    message: str,
    *,
    turn_no: int,
) -> tuple[ConversationContext, str | None, list[str]]:
    """Extract entities, apply overwrite/negation rules, and log slot audit entries.

    Returns (updated_context, transient_raw_contact, updated_slot_names).
    """
    ctx = context.model_copy(deep=True)
    updated_slots: list[str] = []
    transient_raw_contact: str | None = None

    # 1. Explicit intent cancellation / reset (e.g. "算了不退了，帮我查下发货了吗")
    if _INTENT_CANCEL_AFTER_SALES_RE.search(message):
        for sname in ("ticket_type", "issue_summary"):
            if _record_slot_change(ctx, turn_id=turn_no, slot_name=sname, new_value=None, reason="clear"):
                updated_slots.append(sname)
        ctx.followup_turns = 0
        ctx.asked_slots = []
    if _INTENT_CANCEL_PRODUCT_RE.search(message):
        if _record_slot_change(ctx, turn_id=turn_no, slot_name="active_sku_id", new_value=None, reason="clear"):
            updated_slots.append("active_sku_id")

    # 2. Ambiguous order negation without providing a replacement order number
    found_orders = [m.upper() for m in _ORDER_NO_RE.findall(message)]
    if not found_orders and _AMBIGUOUS_ORDER_NEGATION_RE.search(message):
        if _record_slot_change(
            ctx, turn_id=turn_no, slot_name="active_order_no", new_value=None, reason="clear"
        ):
            updated_slots.append("active_order_no")
    elif found_orders:
        # Last mentioned ORD... wins (handles "不是 ORD001 是 ORD002")
        new_order = found_orders[-1]
        reason: Literal["extract", "overwrite"] = "overwrite" if ctx.active_order_no else "extract"
        if _record_slot_change(
            ctx, turn_id=turn_no, slot_name="active_order_no", new_value=new_order, reason=reason
        ):
            updated_slots.append("active_order_no")

    # 3. SKU extraction / overwrite
    found_skus = [m.upper() for m in _SKU_ID_RE.findall(message)]
    if found_skus:
        new_sku = found_skus[-1]
        reason = "overwrite" if ctx.active_sku_id else "extract"
        if _record_slot_change(
            ctx, turn_id=turn_no, slot_name="active_sku_id", new_value=new_sku, reason=reason
        ):
            updated_slots.append("active_sku_id")

    # 4. phone_last4 extraction / overwrite
    explicit_last4 = _EXPLICIT_PHONE_LAST4_RE.findall(message)
    standalone_last4 = _STANDALONE_4_DIGITS_RE.findall(message)
    new_last4: str | None = None
    if explicit_last4:
        new_last4 = explicit_last4[-1]
    elif standalone_last4:
        new_last4 = standalone_last4[-1]
    elif (mobile_hits := _MOBILE_RE.findall(message)):
        new_last4 = mobile_hits[-1][-4:]

    if new_last4:
        reason = "overwrite" if ctx.phone_last4 else "extract"
        if _record_slot_change(
            ctx, turn_id=turn_no, slot_name="phone_last4", new_value=new_last4, reason=reason
        ):
            updated_slots.append("phone_last4")

    # 5. contact_info extraction (11-digit mobile or email ONLY, masked immediately on blackboard)
    mobile_hits = _MOBILE_RE.findall(message)
    email_hits = _EMAIL_RE.findall(message)
    raw_contact: str | None = None
    if mobile_hits:
        raw_contact = mobile_hits[-1]
    elif email_hits:
        raw_contact = email_hits[-1]
    if raw_contact:
        transient_raw_contact = raw_contact
        masked_c = mask_contact(raw_contact)
        reason = "overwrite" if ctx.contact_info else "extract"
        if _record_slot_change(
            ctx, turn_id=turn_no, slot_name="contact_info", new_value=masked_c, reason=reason
        ):
            updated_slots.append("contact_info")

    # 6. customer_name extraction
    if (name_match := _CUSTOMER_NAME_RE.search(message)):
        candidate = name_match.group(1)
        if candidate not in {"店长", "管理员", "客户", "买家"}:
            reason = "overwrite" if ctx.customer_name else "extract"
            if _record_slot_change(
                ctx, turn_id=turn_no, slot_name="customer_name", new_value=candidate, reason=reason
            ):
                updated_slots.append("customer_name")

    # 7. Intent & ticket_type inference
    new_intent = infer_intent_from_message(message, ctx)
    if new_intent != "NONE":
        if ctx.pending_intent != new_intent:
            reason = "overwrite" if ctx.pending_intent != "NONE" else "extract"
            if _record_slot_change(
                ctx, turn_id=turn_no, slot_name="pending_intent", new_value=new_intent, reason=reason
            ):
                updated_slots.append("pending_intent")
            if new_intent != "AFTER_SALES":
                if _record_slot_change(
                    ctx, turn_id=turn_no, slot_name="ticket_type", new_value=None, reason="clear"
                ):
                    updated_slots.append("ticket_type")
                if _record_slot_change(
                    ctx, turn_id=turn_no, slot_name="issue_summary", new_value=None, reason="clear"
                ):
                    updated_slots.append("issue_summary")
                ctx.followup_turns = 0
                ctx.asked_slots = []

    if ctx.pending_intent == "AFTER_SALES":
        t_type = infer_ticket_type_from_message(message)
        if t_type is not None:
            reason = "overwrite" if ctx.ticket_type else "extract"
            if _record_slot_change(
                ctx, turn_id=turn_no, slot_name="ticket_type", new_value=t_type, reason=reason
            ):
                updated_slots.append("ticket_type")

        issue_signals = (
            "划痕",
            "破损",
            "坏点",
            "卡涩",
            "失灵",
            "充不上电",
            "噪音",
            "漏发",
            "发错",
            "还没发",
            "催发货",
            "开票",
            "发票",
            "降价",
            "差价",
            "坏了",
            "故障",
            "不喜欢",
            "不合适",
        )
        if (
            any(sig in message for sig in issue_signals)
            or (ctx.ticket_type is not None and "issue_summary" in ctx.asked_slots and len(message.strip()) >= 4)
        ) and not (
            ctx.ticket_submission_state == "CREATED" and _TICKET_CONFIRM_RE.match(message)
        ):
            summary_val = message.strip()[:300]
            reason = "overwrite" if ctx.issue_summary else "extract"
            if _record_slot_change(
                ctx, turn_id=turn_no, slot_name="issue_summary", new_value=summary_val, reason=reason
            ):
                updated_slots.append("issue_summary")

    # 8. Ticket submission state machine (prevents duplicate tickets on confirmation turns)
    if ctx.pending_intent != "AFTER_SALES":
        ctx.ticket_submission_state = "IDLE"
    elif ctx.ticket_submission_state == "CREATED":
        if (
            ctx.active_order_no != ctx.last_created_ticket_order_no
            or ctx.ticket_type != ctx.last_created_ticket_type
        ):
            ctx.ticket_submission_state = "COLLECTING"
    elif ctx.ticket_submission_state == "IDLE":
        ctx.ticket_submission_state = "COLLECTING"

    return ctx, transient_raw_contact, updated_slots

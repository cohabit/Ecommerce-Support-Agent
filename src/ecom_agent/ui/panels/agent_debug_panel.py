"""Right-pane Agent observability panel: agent flow, Chinese slot cards, perf strip, event timeline."""

from __future__ import annotations

import html
from typing import Any

import streamlit as st

from ecom_agent.ui.api_client import ApiClient, ApiError

AGENT_LABELS: tuple[tuple[str, str], ...] = (
    ("triage_agent", "总控分流"),
    ("product_agent", "商品导购"),
    ("order_logistics_agent", "订单物流"),
    ("after_sales_agent", "售后工单"),
    ("policy_faq_agent", "店铺政策"),
)
AGENT_LABEL_MAP: dict[str, str] = dict(AGENT_LABELS)
_EXTRA_ACTOR_LABELS = {"guardrail_pipeline": "安全护栏", "ops_reviewer": "运营审核"}

SLOT_DISPLAY_FIELDS: tuple[tuple[str, str], ...] = (
    ("customer_name", "买家姓名"),
    ("phone_last4", "手机尾号"),
    ("active_order_no", "当前订单"),
    ("active_sku_id", "当前商品"),
    ("pending_intent", "当前意图"),
    ("ticket_type", "售后类型"),
    ("issue_summary", "问题摘要"),
    ("contact_info", "联系方式"),
)
EMPTY_SLOT_TEXT = "未填写"
INTENT_LABELS = {
    "PRODUCT": "商品咨询",
    "ORDER_LOGISTICS": "订单物流",
    "AFTER_SALES": "售后服务",
    "POLICY_FAQ": "政策咨询",
}
TICKET_TYPE_LABELS = {
    "RETURN": "退货",
    "EXCHANGE": "换货",
    "URGE_SHIPPING": "催发货",
    "INVOICE": "开票",
    "COMPLAINT": "投诉",
}
CUSTOMER_DISPLAY_NAMES = {
    "cust_001": "林先生",
    "cust_002": "陈女士",
    "cust_003": "王先生",
}
ORDER_STATUS_LABELS = {
    "PAID": "已付款",
    "SHIPPED": "已发货",
    "DELIVERED": "已签收",
    "CANCELLED": "已取消",
    "REFUNDED": "已退款",
}

COLOR_BLUE = "#2563eb"
COLOR_RED = "#dc2626"
COLOR_PURPLE = "#7c3aed"
COLOR_YELLOW = "#d97706"
COLOR_GREEN = "#16a34a"
COLOR_ORANGE = "#ea580c"
COLOR_GRAY = "#64748b"

_GUARDRAIL_NAMES = {
    "safety_injection": "安全护栏",
    "relevance": "相关性护栏",
    "pii_redactor": "PII 脱敏",
    "loop_guard": "循环保护",
}


def agent_cn(agent_id: str | None) -> str:
    """Chinese display name for an agent/actor identifier (English ID is kept for tooltips)."""
    if not agent_id:
        return "-"
    return AGENT_LABEL_MAP.get(agent_id) or _EXTRA_ACTOR_LABELS.get(agent_id) or agent_id


def latest_turn_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Events of the most recent chat turn, in execution order."""
    chat_events = [e for e in events if e.get("event_type") != "ops_review"]
    if not chat_events:
        return []
    last_turn = max(int(e.get("turn_no", 0)) for e in chat_events)
    return [e for e in chat_events if int(e.get("turn_no", 0)) == last_turn]


def build_agent_flow_states(
    current_agent: str,
    events: list[dict[str, Any]],
) -> list[dict[str, str]]:
    """Per-agent state for the horizontal flow bar: active | visited | idle."""
    known = {agent_id for agent_id, _ in AGENT_LABELS}
    visited: set[str] = set()
    for evt in latest_turn_events(events):
        name = str(evt.get("agent_name", ""))
        if name in known:
            visited.add(name)
        meta = evt.get("metadata_json") or {}
        for key in ("from_agent", "to_agent"):
            if meta.get(key) in known:
                visited.add(str(meta[key]))
    states: list[dict[str, str]] = []
    for agent_id, label in AGENT_LABELS:
        if agent_id == current_agent:
            state = "active"
        elif agent_id in visited:
            state = "visited"
        else:
            state = "idle"
        states.append({"agent_id": agent_id, "label": label, "state": state})
    return states


def build_slot_display_rows(context_slots: dict[str, Any] | None) -> list[dict[str, str]]:
    """Eight Chinese slot rows; empty values are rendered as '未填写' (never NULL)."""
    slots = context_slots or {}
    rows: list[dict[str, str]] = []
    for key, label in SLOT_DISPLAY_FIELDS:
        raw = slots.get(key)
        if raw is None or str(raw).strip() == "" or str(raw) == "NONE":
            value = EMPTY_SLOT_TEXT
        elif key == "pending_intent":
            value = INTENT_LABELS.get(str(raw), str(raw))
        elif key == "ticket_type":
            value = TICKET_TYPE_LABELS.get(str(raw), str(raw))
        else:
            value = str(raw)
        rows.append({"key": key, "label": label, "value": value})
    return rows


def format_event_card(evt: dict[str, Any]) -> dict[str, Any]:
    """Convert one AgentEvent DTO into a Chinese card with status text, colour and latency."""
    etype = str(evt.get("event_type", ""))
    meta: dict[str, Any] = evt.get("metadata_json") or {}
    content = str(evt.get("content", ""))
    latency = meta.get("duration_ms", evt.get("latency_ms", 0)) or 0

    if etype == "guardrail_check":
        name = _GUARDRAIL_NAMES.get(str(meta.get("guardrail_name", "")), "护栏")
        if meta.get("passed", True):
            title, status, color = f"{name}检查", "护栏通过", COLOR_BLUE
        else:
            title, status, color = f"{name}拦截", "护栏阻断", COLOR_RED
    elif etype == "context_update":
        if meta.get("degraded"):
            title, status, color = "模型降级", "降级", COLOR_ORANGE
        else:
            title, status, color = "槽位更新", "已更新", COLOR_GRAY
    elif etype == "handoff":
        title, status, color = "Agent 转交", "Handoff", COLOR_PURPLE
    elif etype == "tool_call":
        title, status, color = "工具调用", "调用中", COLOR_YELLOW
    elif etype == "tool_output":
        if meta.get("success", True):
            title, status, color = "工具返回", "成功", COLOR_GREEN
        else:
            title, status, color = "工具返回", "被拒绝", COLOR_RED
    elif etype == "message":
        if meta.get("degraded"):
            title, status, color = "最终回复", "降级回复", COLOR_ORANGE
        else:
            title, status, color = "最终回复", "已生成", COLOR_GREEN
    elif etype == "ops_review":
        title, status, color = "运营审批", "已审批", COLOR_PURPLE
    else:
        title, status, color = etype or "事件", "-", COLOR_GRAY

    return {
        "title_cn": title,
        "agent_id": str(evt.get("agent_name", "")),
        "agent_cn": agent_cn(str(evt.get("agent_name", ""))),
        "status_text": status,
        "color_hex": color,
        "latency_text": f"{float(latency):.1f} ms" if latency else "< 1 ms",
        "summary": content[:90] + ("…" if len(content) > 90 else ""),
        "metadata": meta,
    }


def _inject_css() -> None:
    st.markdown(
        """
<style>
.agent-flow{display:flex;flex-wrap:wrap;gap:6px;row-gap:6px;margin:4px 0 10px 0}
.agent-node{white-space:nowrap;padding:3px 10px;border-radius:14px;font-size:12.5px;border:1px solid #cbd5e1;color:#64748b;background:#f1f5f9}
.agent-node.active{background:#16a34a;color:#fff;border-color:#16a34a;font-weight:600}
.agent-node.visited{background:#dcfce7;color:#166534;border-color:#86efac}
.slot-card{border:1px solid #e2e8f0;border-radius:8px;padding:6px 10px;margin-bottom:6px;background:#fff;min-height:54px}
.slot-card .k{font-size:12px;color:#64748b}
.slot-card .v{font-size:14px;color:#0f172a;word-break:break-all}
.slot-card .v.empty{color:#94a3b8}
.evt-card{border-left:4px solid #64748b;padding:4px 10px;margin:4px 0;background:#f8fafc;border-radius:4px}
.evt-card .h{font-size:13px;font-weight:600;color:#0f172a}
.evt-card .m{font-size:12px;color:#334155}
.perf-chip{display:inline-block;margin:2px 6px 2px 0;padding:2px 8px;border-radius:10px;background:#eff6ff;color:#1e3a8a;font-size:12px}
</style>
""",
        unsafe_allow_html=True,
    )


def _render_flow(states: list[dict[str, str]]) -> None:
    nodes = "".join(
        f'<span class="agent-node {s["state"]}" title="{html.escape(s["agent_id"])}">'
        f'{"● " if s["state"] == "active" else ("✓ " if s["state"] == "visited" else "○ ")}'
        f'{html.escape(s["label"])}</span>'
        for s in states
    )
    st.markdown(f'<div class="agent-flow">{nodes}</div>', unsafe_allow_html=True)


def _render_slots(rows: list[dict[str, str]]) -> None:
    for start in (0, 4):
        cols = st.columns(4)
        for col, row in zip(cols, rows[start : start + 4]):
            empty = " empty" if row["value"] == EMPTY_SLOT_TEXT else ""
            col.markdown(
                f'<div class="slot-card" title="{html.escape(row["key"])}">'
                f'<div class="k">{html.escape(row["label"])}</div>'
                f'<div class="v{empty}">{html.escape(row["value"])}</div></div>',
                unsafe_allow_html=True,
            )


def _render_perf(perf: dict[str, Any] | None) -> None:
    if not perf:
        st.caption("发送消息后展示单轮性能摘要。")
        return
    commit = perf.get("db_commit_ms")
    chips = [
        f"总耗时 {perf.get('total_ms', 0):.1f} ms",
        f"Provider {perf.get('provider_ms', 0):.1f} ms",
        f"工具 {perf.get('tool_ms', 0):.1f} ms",
        f"DB 提交 {commit:.1f} ms" if commit is not None else "DB 提交 -",
        f"Handoff {perf.get('handoff_hops', 0)} 次",
        f"工具 {perf.get('tools_used', 0)} 次",
        f"步数 {perf.get('steps_used', 0)}",
        "已降级" if perf.get("degraded") else "未降级",
        f"循环保护触发 {perf.get('loop_guard_attempts', 0)} 次（实际成环 {perf.get('routing_loops', 0)}）",
    ]
    st.markdown("".join(f'<span class="perf-chip">{html.escape(c)}</span>' for c in chips), unsafe_allow_html=True)


def _render_timeline(events: list[dict[str, Any]], user_input: str | None) -> None:
    cards = [format_event_card(e) for e in latest_turn_events(events)]
    if user_input:
        st.markdown(
            '<div class="evt-card" style="border-left-color:#0f172a"><div class="h" style="color:#0f172a">用户输入（已脱敏）</div>'
            f'<div class="m">{html.escape(user_input[:90])}</div></div>',
            unsafe_allow_html=True,
        )
    for card in cards:
        st.markdown(
            f'<div class="evt-card" style="border-left-color:{card["color_hex"]}">'
            f'<div class="h" style="color:{card["color_hex"]}">{html.escape(card["title_cn"])} · '
            f'{html.escape(card["status_text"])}</div>'
            f'<div class="m" title="{html.escape(card["agent_id"])}">{html.escape(card["agent_cn"])} · '
            f'{html.escape(card["latency_text"])} · {html.escape(card["summary"])}</div></div>',
            unsafe_allow_html=True,
        )
        if card["metadata"]:
            with st.expander("查看 metadata", expanded=False):
                st.json(card["metadata"], expanded=False)


def render_agent_debug_panel(client: ApiClient) -> None:
    _inject_css()
    st.subheader("Agent 运行观测")

    trace = st.session_state.get("latest_trace")
    events: list[dict[str, Any]] = trace.get("events", []) if trace else []
    current_agent = trace.get("current_agent", "triage_agent") if trace else "triage_agent"

    st.markdown("**Agent 流程**")
    _render_flow(build_agent_flow_states(current_agent, events))

    st.markdown("**槽位黑板**")
    slots = trace.get("context_slots") if trace else None
    if slots:
        _render_slots(build_slot_display_rows(slots))
        with st.expander("查看原始槽位 JSON", expanded=False):
            st.json(slots, expanded=True)
    else:
        st.info("发送首条消息后展示实时槽位。")

    with st.expander("单轮性能与事件时间线（默认折叠）", expanded=False):
        st.markdown("**单轮性能摘要**")
        _render_perf(st.session_state.get("last_perf") or (trace or {}).get("perf_summary"))
        st.markdown("**事件时间线（最近一轮）**")
        if events:
            _render_timeline(events, st.session_state.get("last_user_message"))
        else:
            st.caption("暂无轨迹事件。")

    with st.expander("店内商品目录（按需加载）", expanded=False):
        if st.button("加载商品目录", key="load_catalog_btn"):
            try:
                st.session_state["_cached_catalog"] = client.list_products(limit=10, offset=0)
            except ApiError as exc:
                st.warning(f"目录加载失败：{exc.detail}")
        prods = st.session_state.get("_cached_catalog")
        if prods:
            st.caption(f"在售 SKU 总数：{prods.get('total', 0)}")
            for p in prods.get("items", []):
                st.text(f"{p['sku_id']} | {p['name']} | ¥{p['price_cents'] / 100:.2f} | 库存 {p['stock_qty']}")
        else:
            st.caption("点击上方按钮按需拉取商品目录，避免每次交互重复请求。")

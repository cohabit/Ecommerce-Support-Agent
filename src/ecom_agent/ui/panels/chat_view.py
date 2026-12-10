"""Left-pane buyer chat view calling FastAPI via ApiClient (quick prompts + ticket receipt)."""

from __future__ import annotations

from typing import Any

import streamlit as st

from ecom_agent.ui.api_client import ApiClient, ApiError
from ecom_agent.ui.panels.agent_debug_panel import (
    CUSTOMER_DISPLAY_NAMES,
    TICKET_TYPE_LABELS,
    agent_cn,
)

QUICK_PROMPTS: tuple[str, ...] = (
    "推荐 500 元以内的降噪耳机",
    "查询订单 ORD20261101001 的物流",
    "我要申请退货",
    "七天无理由退货拆封后可以吗",
)

_CHAT_STATE_KEYS = (
    "conversation_id",
    "chat_messages",
    "latest_trace",
    "last_perf",
    "last_created_ticket",
    "last_degraded",
    "last_guardrail_blocked",
    "last_user_message",
)


def reset_chat_state() -> None:
    """Clear all per-conversation UI state (new session or buyer identity switch)."""
    for key in _CHAT_STATE_KEYS:
        st.session_state[key] = [] if key == "chat_messages" else None


def _submit(client: ApiClient, *, customer_id: str, conv_id: str | None, prompt: str) -> None:
    with st.spinner("客服正在回复，请稍候..."):
        resp: dict[str, Any] = client.chat(
            customer_id=customer_id,
            conversation_id=conv_id,
            message=prompt,
        )
    cid = resp["conversation_id"]
    st.session_state["conversation_id"] = cid
    st.session_state["last_degraded"] = resp.get("degraded", False)
    st.session_state["last_guardrail_blocked"] = resp.get("guardrail_blocked", False)
    st.session_state["last_perf"] = resp.get("perf_summary")
    st.session_state["last_created_ticket"] = resp.get("last_created_ticket")
    hist = client.get_history(customer_id=customer_id, conversation_id=cid, limit=100, offset=0)
    items = hist.get("items", [])
    st.session_state["chat_messages"] = items
    # Store ONLY the server-redacted user message (never raw plaintext PII) for timeline display
    last_redacted_user = next(
        (m.get("content_redacted", "") for m in reversed(items) if m.get("role") == "user"),
        "",
    )
    st.session_state["last_user_message"] = last_redacted_user
    st.session_state["latest_trace"] = client.get_trace(conversation_id=cid, customer_id=customer_id)


def _render_ticket_receipt(ticket: dict[str, Any]) -> None:
    with st.container(border=True):
        st.markdown("**✅ 售后工单已登记**")
        st.markdown(
            f"- 工单号：`{ticket.get('ticket_no')}`　订单：`{ticket.get('order_no')}`\n"
            f"- 类型：{TICKET_TYPE_LABELS.get(str(ticket.get('ticket_type')), ticket.get('ticket_type'))}　"
            f"状态：**待运营人工审核**\n"
            f"- 联系方式（已脱敏）：`{ticket.get('contact_masked') or '-'}`"
        )


def render_chat_view(client: ApiClient, *, customer_id: str) -> None:
    st.subheader("买家对话端")
    st.caption("数码影音与电脑外设自营店 · 可咨询商品、查订单物流、办理售后、了解店铺政策")

    conv_id: str | None = st.session_state.get("conversation_id")
    col_a, col_b = st.columns([3, 1])
    with col_a:
        customer_label = CUSTOMER_DISPLAY_NAMES.get(customer_id, customer_id)
    st.caption(f"当前买家：{customer_label} ｜ 会话：{conv_id or '（新会话）'}")
    with col_b:
        if st.button("新建会话", use_container_width=True):
            reset_chat_state()
            st.rerun()

    messages = st.session_state.get("chat_messages") or []
    if conv_id and not messages:
        try:
            messages = client.get_history(
                customer_id=customer_id, conversation_id=conv_id, limit=50, offset=0
            ).get("items", [])
            st.session_state["chat_messages"] = messages
        except ApiError as exc:
            st.warning(f"加载历史记录失败：{exc.detail}")

    quick_prompt: str | None = None
    if not messages:
        st.info("欢迎光临！点击下方快捷问题，或直接输入您的需求。")
        qcols = st.columns(2)
        for idx, text in enumerate(QUICK_PROMPTS):
            if qcols[idx % 2].button(text, key=f"quick_{idx}", use_container_width=True):
                quick_prompt = text

    chat_box = st.container(height=360, border=True)
    with chat_box:
        for msg in messages:
            role = msg.get("role", "assistant")
            with st.chat_message(role):
                if msg.get("agent_name"):
                    st.caption(f"{agent_cn(msg['agent_name'])}")
                st.write(msg.get("content_redacted", ""))

    if st.session_state.get("last_degraded"):
        st.warning("本轮回复由离线规则引擎降级生成。")
    if st.session_state.get("last_guardrail_blocked"):
        st.error("本轮输入已触发安全/相关性护栏拦截。")
    ticket = st.session_state.get("last_created_ticket")
    if ticket:
        _render_ticket_receipt(ticket)

    prompt = st.chat_input("输入问题，如：500元以内的降噪耳机有哪些？") or quick_prompt
    if prompt:
        try:
            _submit(client, customer_id=customer_id, conv_id=conv_id, prompt=prompt)
            st.rerun()
        except ApiError as exc:
            st.error(f"请求失败（HTTP {exc.status_code}）：{exc.detail}")

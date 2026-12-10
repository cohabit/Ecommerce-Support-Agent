"""Operations ticket review desk: stat cards, paginated list, detail pane, and approval workflow."""

from __future__ import annotations

from typing import Any

import streamlit as st

from ecom_agent.ui.api_client import ApiClient, ApiError
from ecom_agent.ui.panels.agent_debug_panel import (
    CUSTOMER_DISPLAY_NAMES,
    ORDER_STATUS_LABELS,
    TICKET_TYPE_LABELS,
    format_event_card,
)

PAGE_SIZE = 10
STATUS_LABELS: dict[str, tuple[str, str]] = {
    "PENDING_REVIEW": ("待审核", "#d97706"),
    "APPROVED": ("已通过", "#16a34a"),
    "REJECTED": ("已驳回", "#dc2626"),
    "RESOLVED": ("已完成", "#2563eb"),
}
_ACTION_FLASH = {
    "APPROVED": "已审批通过",
    "REJECTED": "已驳回",
    "RESOLVED": "已标记完成",
}
HTTP_HINTS = {
    401: "管理员口令无效或未填写，请点击左侧“一键填入本地演示口令”或重新输入",
    404: "工单不存在",
    409: "非法状态流转或重复提交（须先批准再办结）",
    422: "请求参数不合法",
    503: "存储不可用，请检查数据库可写状态",
}
_NEXT_ACTIONS = {
    "PENDING_REVIEW": (("APPROVED", "✅ 通过"), ("REJECTED", "⛔ 驳回")),
    "APPROVED": (("RESOLVED", "🏁 标记完成"),),
}


def friendly_http_error(status_code: int, detail: str) -> str:
    """Chinese explanation including the explicit HTTP status code."""
    return f"HTTP {status_code}：{HTTP_HINTS.get(status_code, '请求失败')}（{detail}）"


def format_ticket_list_label(ticket: dict[str, Any]) -> str:
    """Two-line ticket button label so ticket number and order number do not clip at 1280px."""
    status_cn = STATUS_LABELS.get(ticket["status"], (ticket["status"],))[0]
    return f"{status_cn} · {ticket['ticket_no']}  \n订单 {ticket['order_no']}"


def format_status_option(value: str) -> str:
    """Chinese label for status filter dropdown while preserving enum value."""
    return "全部状态" if value == "全部" else STATUS_LABELS.get(value, (value,))[0]


def format_type_option(value: str) -> str:
    """Chinese label for ticket type filter dropdown while preserving enum value."""
    return "全部类型" if value == "全部" else TICKET_TYPE_LABELS.get(value, value)


def _badge(status: str) -> str:
    label, color = STATUS_LABELS.get(status, (status, "#64748b"))
    return f'<span style="background:{color};color:#fff;padding:2px 10px;border-radius:10px;font-size:12px;white-space:nowrap">{label}</span>'


def _render_detail(client: ApiClient, token: str, ticket: dict[str, Any]) -> None:
    customer_label = CUSTOMER_DISPLAY_NAMES.get(ticket["customer_id"], ticket["customer_id"])
    with st.container(border=True):
        st.markdown(
            f'<div style="display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin-bottom:8px">'
            f'<span style="font-size:18px;font-weight:700;word-break:break-all">{ticket["ticket_no"]}</span>'
            f'{_badge(ticket["status"])}</div>',
            unsafe_allow_html=True,
        )
        st.markdown(
            f"- 类型：{TICKET_TYPE_LABELS.get(ticket['ticket_type'], ticket['ticket_type'])}　"
            f"订单：`{ticket['order_no']}`　买家：{customer_label}\n"
            f"- 联系方式（脱敏）：`{ticket['contact_masked']}`\n"
            f"- 问题描述：{ticket['description']}\n"
            f"- 审核人：`{ticket.get('reviewed_by') or '-'}`　备注：{ticket.get('operator_note') or '-'}"
        )

    with st.expander("关联订单详情（按需加载）", expanded=False):
        order_cache: dict[str, Any] = st.session_state.setdefault("_ops_order_cache", {})
        if st.button("加载订单详情", key=f"load_order_{ticket['ticket_no']}"):
            try:
                order_cache[ticket["order_no"]] = client.get_order_as_operator(
                    order_no=ticket["order_no"],
                    operator_token=token,
                )
            except ApiError as exc:
                st.error(friendly_http_error(exc.status_code, exc.detail))
        order = order_cache.get(ticket["order_no"])
        if order:
            items = "、".join(f"{i['name']} x{i['quantity']}" for i in order.get("items", []))
            order_status_cn = ORDER_STATUS_LABELS.get(order["status"], order["status"])
            st.write(f"订单状态：{order_status_cn} ｜ 实付：¥{order['total_cents'] / 100:.2f} ｜ 商品：{items}")
        else:
            st.caption("点击上方按钮按需查询关联订单。")

    with st.expander("关联会话轨迹（按需加载）", expanded=False):
        trace_cache: dict[str, Any] = st.session_state.setdefault("_ops_trace_cache", {})
        if st.button("加载会话轨迹", key=f"load_trace_{ticket['ticket_no']}"):
            try:
                trace_cache[ticket["conversation_id"]] = client.get_trace(
                    conversation_id=ticket["conversation_id"],
                    operator_token=token,
                )
            except ApiError as exc:
                st.error(friendly_http_error(exc.status_code, exc.detail))
        trace = trace_cache.get(ticket["conversation_id"])
        if trace:
            for evt in trace.get("events", [])[-12:]:
                card = format_event_card(evt)
                st.markdown(f"**{card['title_cn']}** · {card['status_text']} · {card['agent_cn']} · {card['summary']}")
        else:
            st.caption("点击上方按钮按需查看该工单的对话轨迹。")

    actions = _NEXT_ACTIONS.get(ticket["status"], ())
    if not actions:
        st.caption("该工单已处于终态，无可执行审批操作。")
        return
    note = st.text_input("审批备注", value="核实无误", key=f"note_{ticket['ticket_no']}")
    cols = st.columns(len(actions))
    for col, (action, label) in zip(cols, actions):
        if col.button(label, key=f"act_{ticket['ticket_no']}_{action}", use_container_width=True):
            try:
                updated = client.review_ops_ticket(
                    operator_token=token,
                    ticket_no=ticket["ticket_no"],
                    action=action,
                    operator_note=note,
                )
                st.session_state["ops_selected"] = updated
                st.session_state["ops_flash"] = (
                    f"工单 {updated['ticket_no']} {_ACTION_FLASH.get(updated['status'], '状态已更新')}"
                )
                st.rerun()
            except ApiError as exc:
                st.error(f"审批失败：{friendly_http_error(exc.status_code, exc.detail)}")


def render_ops_ticket_panel(
    client: ApiClient,
    *,
    operator_token: str,
    prefetched_tickets: list[dict[str, Any]] | None = None,
) -> None:
    st.subheader("运营工单审核台")
    if not operator_token:
        st.info("请先在左侧点击「一键填入本地演示口令」或输入管理员口令，即可查看并审批工单。")
        return

    if prefetched_tickets is None:
        try:
            prefetched_tickets = list(
                client.list_ops_tickets(operator_token=operator_token, limit=100, offset=0).get("items", [])
            )
        except ApiError as exc:
            st.error(f"拉取工单失败：{friendly_http_error(exc.status_code, exc.detail)}")
            return

    counts = {status: 0 for status in STATUS_LABELS}
    for item in prefetched_tickets:
        st_code = item.get("status")
        if st_code in counts:
            counts[st_code] += 1

    if st.session_state.get("ops_flash"):
        st.success(st.session_state.pop("ops_flash"))
    for col, (status, (label, _)) in zip(st.columns(4), STATUS_LABELS.items()):
        col.metric(label, counts[status], help=f"状态码：{status}")

    left, right = st.columns([1.0, 1.7], gap="medium")
    with left:
        status_filter = st.selectbox(
            "状态筛选",
            ["全部", *STATUS_LABELS.keys()],
            index=1,
            format_func=format_status_option,
            key="ops_status_filter",
        )
        type_filter = st.selectbox(
            "类型筛选",
            ["全部", *TICKET_TYPE_LABELS.keys()],
            format_func=format_type_option,
            key="ops_type_filter",
        )
        filtered = [
            item
            for item in prefetched_tickets
            if (status_filter == "全部" or item.get("status") == status_filter)
            and (type_filter == "全部" or item.get("ticket_type") == type_filter)
        ]
        total = len(filtered)
        page = int(st.session_state.get("ops_page", 0))
        last_page = max(0, (total - 1) // PAGE_SIZE)
        if page > last_page:
            st.session_state["ops_page"] = page = last_page
        page_items = filtered[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]
        st.caption(f"共 {total} 条 · 第 {page + 1}/{last_page + 1} 页")
        selected = st.session_state.get("ops_selected") or {}
        for t in page_items:
            label = format_ticket_list_label(t)
            is_sel = t["ticket_no"] == selected.get("ticket_no")
            if st.button(label, key=f"pick_{t['ticket_no']}", type="primary" if is_sel else "secondary", use_container_width=True):
                st.session_state["ops_selected"] = t
                st.rerun()
        prev_col, next_col = st.columns(2)
        if prev_col.button("上一页", disabled=page <= 0, key="ops_prev"):
            st.session_state["ops_page"] = page - 1
            st.rerun()
        if next_col.button("下一页", disabled=page >= last_page, key="ops_next"):
            st.session_state["ops_page"] = page + 1
            st.rerun()

    with right:
        selected = st.session_state.get("ops_selected")
        if selected:
            _render_detail(client, operator_token, selected)
        else:
            st.info("请在左侧选择一张工单查看详情并审批。")

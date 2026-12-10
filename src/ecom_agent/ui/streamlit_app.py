"""Streamlit dual-pane workbench entrypoint (strictly isolated via ApiClient)."""

from __future__ import annotations

import os
from typing import Any

import streamlit as st

from ecom_agent.ui.api_client import ApiClient, ApiError
from ecom_agent.ui.panels import (
    render_agent_debug_panel,
    render_chat_view,
    render_ops_ticket_panel,
)
from ecom_agent.ui.panels.agent_debug_panel import CUSTOMER_DISPLAY_NAMES, agent_cn
from ecom_agent.ui.panels.chat_view import reset_chat_state
from ecom_agent.ui.panels.ops_ticket_panel import friendly_http_error

PAGE_CHAT = "智能客服工作台"
PAGE_OPS = "运营工单审核台"


def fetch_api_status(client: ApiClient) -> dict[str, Any]:
    try:
        health = client.health()
        ready = client.ready()
        return {
            "ok": True,
            "llm_mode": health.get("llm_mode", "offline"),
            "storage_writable": bool(ready.get("storage_writable")),
            "error": None,
        }
    except ApiError as exc:
        detail = exc.payload if isinstance(exc.payload, dict) else {}
        return {
            "ok": False,
            "llm_mode": "unknown",
            "storage_writable": bool(detail.get("storage_writable", False)),
            "error": exc.detail,
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "llm_mode": "unknown",
            "storage_writable": False,
            "error": str(exc),
        }


def build_status_bar_items(
    api_status: dict[str, Any],
    *,
    page: str,
    conv_id: str | None,
    active_agent: str | None,
    operator_authed: bool,
    show_debug: bool = False,
) -> list[tuple[str, str]]:
    """Build page-scoped status bar items in plain Chinese."""
    mode_raw = str(api_status.get("llm_mode", "offline")).lower()
    mode_label = "在线大模型" if mode_raw == "online" else ("离线规则" if mode_raw == "offline" else "未知")
    storage_label = "正常可写" if api_status.get("storage_writable") else "只读异常"
    health_label = "在线" if api_status.get("ok") else "异常"
    if page == PAGE_OPS:
        return [
            ("服务状态", health_label),
            ("运行模式", mode_label),
            ("数据存储", storage_label),
            ("当前页面", "运营审核"),
            ("当前操作人", "已认证" if operator_authed else "未认证"),
        ]
    items: list[tuple[str, str]] = [
        ("服务状态", health_label),
        ("运行模式", mode_label),
        ("数据存储", storage_label),
        ("当前接待", agent_cn(active_agent) if active_agent else "待分流"),
    ]
    if show_debug:
        items.append(("当前会话", conv_id or "新会话"))
    return items


def render_status_bar(items: list[tuple[str, str]], error: str | None = None) -> None:
    cols = st.columns(len(items))
    for col, (k, v) in zip(cols, items):
        col.markdown(f"**{k}**：{v}")
    if error:
        st.error(f"后端服务异常：{error}")


def main() -> None:
    st.set_page_config(page_title="电商多智能体客服系统", layout="wide")
    base_url = os.getenv("API_BASE_URL") or os.getenv("ECOM_API_BASE_URL") or "http://127.0.0.1:8000"
    client = ApiClient(base_url=base_url)

    with st.sidebar:
        st.title("电商客服控制台")
        page = st.radio("工作区", [PAGE_CHAT, PAGE_OPS], key="nav_page")
        customer_id = "cust_001"
        show_debug = False
        operator_token = ""
        if page == PAGE_CHAT:
            customer_id = st.selectbox(
                "测试买家",
                ["cust_001", "cust_002", "cust_003"],
                format_func=lambda cid: CUSTOMER_DISPLAY_NAMES.get(cid, cid),
                key="customer_select",
            )
            if st.button("新建会话", use_container_width=True):
                reset_chat_state()
                st.rerun()
            show_debug = st.toggle("显示开发者调试面板", value=False, key="show_debug_panel")
        else:
            is_prod = os.getenv("APP_ENV", "development").lower() == "production"
            if not is_prod and st.button("一键填入本地演示口令", use_container_width=True, key="fill_demo_token"):
                st.session_state["operator_token"] = os.getenv("OPERATOR_TOKEN", "dev-operator-token-change-me")
                st.rerun()
            operator_token = st.text_input(
                "管理员口令",
                type="password",
                key="operator_token",
                help="生产环境请手动输入强运营口令；本地演示可点击上方按钮一键填入。",
            )
        st.divider()
        if st.button("刷新服务状态", use_container_width=True, key="refresh_api_status"):
            st.session_state["_api_status"] = fetch_api_status(client)
            st.rerun()

    if "_api_status" not in st.session_state:
        st.session_state["_api_status"] = fetch_api_status(client)
    api_status = st.session_state["_api_status"]
    latest_trace = st.session_state.get("latest_trace")
    conv_id = st.session_state.get("conversation_id")
    active_agent = (latest_trace or {}).get("current_agent")

    if page == PAGE_OPS:
        prefetched_tickets: list[dict[str, Any]] | None = None
        ops_fetch_error: ApiError | None = None
        operator_authed = False
        if operator_token:
            try:
                resp = client.list_ops_tickets(operator_token=operator_token, limit=100, offset=0)
                prefetched_tickets = list(resp.get("items", []))
                operator_authed = True
            except ApiError as exc:
                ops_fetch_error = exc
                operator_authed = exc.status_code != 401
        render_status_bar(
            build_status_bar_items(
                api_status,
                page=page,
                conv_id=conv_id,
                active_agent=active_agent,
                operator_authed=operator_authed,
            ),
            error=api_status.get("error"),
        )
        st.divider()
        if ops_fetch_error is not None:
            st.error(f"拉取工单失败：{friendly_http_error(ops_fetch_error.status_code, ops_fetch_error.detail)}")
        else:
            render_ops_ticket_panel(
                client,
                operator_token=operator_token,
                prefetched_tickets=prefetched_tickets,
            )
        return

    render_status_bar(
        build_status_bar_items(
            api_status,
            page=page,
            conv_id=conv_id,
            active_agent=active_agent,
            operator_authed=False,
            show_debug=show_debug,
        ),
        error=api_status.get("error"),
    )
    st.divider()
    if show_debug:
        left, right = st.columns([1.15, 1.0], gap="large")
        with left:
            render_chat_view(client, customer_id=customer_id)
        with right:
            render_agent_debug_panel(client)
    else:
        render_chat_view(client, customer_id=customer_id)


if __name__ == "__main__":
    main()

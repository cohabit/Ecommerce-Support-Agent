"""HTTP-only ApiClient communicating exclusively with FastAPI /api/v1/* endpoints."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import httpx


class ApiError(RuntimeError):
    """Raised when the FastAPI backend returns a non-2xx status code."""

    def __init__(
        self,
        status_code: int,
        detail: str,
        payload: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(f"HTTP {status_code}: {detail}")
        self.status_code = status_code
        self.detail = detail
        self.payload = payload or {}


class ApiClient:
    """Thin stateless HTTP client for the Streamlit dual-pane workbench."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8000",
        timeout_s: float = 15.0,
        chat_timeout_s: float = 60.0,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout_s = timeout_s
        self._chat_timeout_s = chat_timeout_s

    def _request(
        self,
        method: str,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        clean_params = {k: v for k, v in (params or {}).items() if v is not None}
        timeout = timeout_s if timeout_s is not None else self._timeout_s
        try:
            with httpx.Client(timeout=timeout) as client:
                resp = client.request(
                    method,
                    f"{self._base_url}{path}",
                    headers=headers,
                    params=clean_params,
                    json=json_body,
                )
        except httpx.TimeoutException as exc:
            raise ApiError(504, "后端响应超时，请稍后重试或切换离线模式。") from exc
        except httpx.HTTPError as exc:
            raise ApiError(503, f"无法连接后端服务：{exc}") from exc
        if resp.status_code >= 400:
            body: dict[str, Any] = {}
            try:
                parsed = resp.json()
                if isinstance(parsed, dict):
                    body = parsed
                detail = str(body.get("detail", resp.text))
            except Exception:
                detail = resp.text
            raise ApiError(resp.status_code, detail, body)
        return resp.json()

    def health(self) -> dict[str, Any]:
        return self._request("GET", "/api/v1/health")

    def ready(self) -> dict[str, Any]:
        return self._request("GET", "/api/v1/ready")

    def chat(
        self,
        *,
        customer_id: str,
        message: str,
        conversation_id: str | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "message": message,
            "request_id": request_id or f"req_{uuid4().hex}",
        }
        if conversation_id:
            body["conversation_id"] = conversation_id
        return self._request(
            "POST",
            "/api/v1/chat",
            headers={"X-Customer-Id": customer_id},
            json_body=body,
            timeout_s=self._chat_timeout_s,
        )

    def get_history(
        self,
        *,
        customer_id: str,
        conversation_id: str,
        limit: int = 20,
        offset: int = 0,
    ) -> dict[str, Any]:
        return self._request(
            "GET",
            f"/api/v1/conversations/{conversation_id}/history",
            headers={"X-Customer-Id": customer_id},
            params={"limit": limit, "offset": offset},
        )

    def get_trace(
        self,
        *,
        conversation_id: str,
        customer_id: str | None = None,
        operator_token: str | None = None,
        turn_no: int | None = None,
    ) -> dict[str, Any]:
        headers: dict[str, str] = {}
        if operator_token:
            headers["X-Operator-Token"] = operator_token
        elif customer_id:
            headers["X-Customer-Id"] = customer_id
        return self._request(
            "GET",
            f"/api/v1/conversations/{conversation_id}/trace",
            headers=headers,
            params={"turn_no": turn_no},
        )

    def list_products(
        self,
        *,
        q: str | None = None,
        category: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> dict[str, Any]:
        return self._request(
            "GET",
            "/api/v1/products",
            params={"q": q, "category": category, "limit": limit, "offset": offset},
        )

    def get_order_as_operator(self, *, order_no: str, operator_token: str) -> dict[str, Any]:
        return self._request(
            "GET",
            f"/api/v1/orders/{order_no}",
            headers={"X-Operator-Token": operator_token},
        )

    def list_ops_tickets(
        self,
        *,
        operator_token: str,
        status_filter: str | None = None,
        ticket_type: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> dict[str, Any]:
        return self._request(
            "GET",
            "/api/v1/ops/tickets",
            headers={"X-Operator-Token": operator_token},
            params={
                "status": status_filter,
                "ticket_type": ticket_type,
                "limit": limit,
                "offset": offset,
            },
        )

    def review_ops_ticket(
        self,
        *,
        operator_token: str,
        ticket_no: str,
        action: str,
        operator_note: str | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/api/v1/ops/tickets/{ticket_no}/review",
            headers={"X-Operator-Token": operator_token},
            json_body={
                "action": action,
                "operator_note": operator_note,
                "request_id": request_id or f"rev_{uuid4().hex}",
            },
        )

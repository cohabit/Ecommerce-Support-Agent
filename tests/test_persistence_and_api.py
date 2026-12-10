"""Tests for REQ-07: SQLite WAL persistence, 3-phase short commits, pagination, idempotency, and 9 API routes."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ecom_agent.api.app import create_app
from ecom_agent.config import AppSettings


@pytest.fixture()
def api_env(tmp_path: Path):
    db_file = tmp_path / "api_test.db"
    settings = AppSettings(
        app_env="test",
        database_url=f"sqlite:///{db_file.as_posix()}",
        llm_mode="offline",
        operator_token="test-op-secret-token",
        operator_actor_id="op_tester",
    )
    app = create_app(settings)
    client = TestClient(app)
    return client, settings


def test_health_ready_and_products_endpoints(api_env):
    client, _settings = api_env
    rh = client.get("/api/v1/health")
    assert rh.status_code == 200
    assert rh.json()["status"] == "ok"
    assert rh.json()["llm_mode"] == "offline"

    rr = client.get("/api/v1/ready")
    assert rr.status_code == 200
    assert rr.json()["ready"] is True
    assert rr.json()["wal_mode"] == "wal"

    rp = client.get("/api/v1/products", params={"q": "降噪耳机", "limit": 5, "offset": 0})
    assert rp.status_code == 200
    assert rp.json()["total"] >= 2


def test_api_auth_401_cross_session_403_and_dual_factor_order(api_env):
    client, settings = api_env

    # Missing X-Customer-Id -> 401
    assert client.post("/api/v1/chat", json={"message": "你好", "request_id": "req_auth_001"}).status_code == 401
    # Missing request_id -> 422
    assert (
        client.post(
            "/api/v1/chat",
            headers={"X-Customer-Id": "cust_001"},
            json={"message": "你好"},
        ).status_code
        == 422
    )

    # Create conv for cust_001
    r1 = client.post(
        "/api/v1/chat",
        headers={"X-Customer-Id": "cust_001"},
        json={"message": "500元以内的降噪耳机有哪些？", "request_id": f"req_{uuid4().hex}"},
    )
    assert r1.status_code == 200
    conv_id = r1.json()["conversation_id"]

    # Cross-customer history/trace -> 403
    assert (
        client.get(
            f"/api/v1/conversations/{conv_id}/history",
            headers={"X-Customer-Id": "cust_002"},
        ).status_code
        == 403
    )
    assert (
        client.get(
            f"/api/v1/conversations/{conv_id}/trace",
            headers={"X-Customer-Id": "cust_002"},
        ).status_code
        == 403
    )

    # Buyer order lookup requires phone_last4 (422 if omitted, 403 on wrong/cross-customer, 200 on valid)
    assert (
        client.get("/api/v1/orders/ORD20261101001", headers={"X-Customer-Id": "cust_001"}).status_code
        == 422
    )
    assert (
        client.get(
            "/api/v1/orders/ORD20261101001",
            headers={"X-Customer-Id": "cust_001"},
            params={"phone_last4": "9999"},
        ).status_code
        == 403
    )
    assert (
        client.get(
            "/api/v1/orders/ORD20261101001",
            headers={"X-Customer-Id": "cust_002"},
            params={"phone_last4": "4321"},
        ).status_code
        == 403
    )
    r_ord = client.get(
        "/api/v1/orders/ORD20261101001",
        headers={"X-Customer-Id": "cust_001"},
        params={"phone_last4": "4321"},
    )
    assert r_ord.status_code == 200
    assert r_ord.json()["total_cents"] == 49900

    # Ops endpoints require valid X-Operator-Token -> 401
    assert client.get("/api/v1/ops/tickets").status_code == 401
    assert client.get("/api/v1/ops/tickets", headers={"X-Operator-Token": "wrong"}).status_code == 401
    r_ops = client.get("/api/v1/ops/tickets", headers={"X-Operator-Token": settings.operator_token})
    assert r_ops.status_code == 200 and r_ops.json()["total"] >= 2

    # Operator bypasses phone_last4 on order lookup
    r_op_ord = client.get(
        "/api/v1/orders/ORD20261101001",
        headers={"X-Operator-Token": settings.operator_token},
    )
    assert r_op_ord.status_code == 200


def test_idempotency_new_conv_and_409_payload_mismatch(api_env):
    client, _settings = api_env
    req_id = f"req_new_{uuid4().hex}"

    r1 = client.post(
        "/api/v1/chat",
        headers={"X-Customer-Id": "cust_001"},
        json={"message": "我要退货，订单 ORD20261101002，尾号 4321，键盘划痕，13812344321", "request_id": req_id},
    )
    assert r1.status_code == 200
    conv_id = r1.json()["conversation_id"]

    # Same request_id + same payload replays exact conversation_id without second ticket
    r2 = client.post(
        "/api/v1/chat",
        headers={"X-Customer-Id": "cust_001"},
        json={"message": "我要退货，订单 ORD20261101002，尾号 4321，键盘划痕，13812344321", "request_id": req_id},
    )
    assert r2.status_code == 200
    assert r2.json()["conversation_id"] == conv_id

    # Same request_id + different payload -> 409
    r_conflict = client.post(
        "/api/v1/chat",
        headers={"X-Customer-Id": "cust_001"},
        json={"message": "改为换货", "request_id": req_id},
    )
    assert r_conflict.status_code == 409


def test_pagination_over_40_items_and_app_recreate_recovery(tmp_path: Path):
    db_file = tmp_path / "restart_test.db"
    settings = AppSettings(
        app_env="test",
        database_url=f"sqlite:///{db_file.as_posix()}",
        llm_mode="offline",
        operator_token="test-op-secret-token",
        operator_actor_id="op_tester",
    )
    app1 = create_app(settings)
    c1 = TestClient(app1)

    r0 = c1.post(
        "/api/v1/chat",
        headers={"X-Customer-Id": "cust_001"},
        json={"message": "查单 ORD20261101001 尾号 4321", "request_id": f"r0_{uuid4().hex}"},
    )
    conv_id = r0.json()["conversation_id"]

    for i in range(21):
        rr = c1.post(
            "/api/v1/chat",
            headers={"X-Customer-Id": "cust_001"},
            json={
                "conversation_id": conv_id,
                "message": "店铺满多少包邮？",
                "request_id": f"r_{i}_{uuid4().hex[:8]}",
            },
        )
        assert rr.status_code == 200

    # Recreate fresh app against same SQLite WAL DB
    app2 = create_app(settings)
    c2 = TestClient(app2)

    all_ids: list[int] = []
    offset = 0
    total = 0
    while True:
        rp = c2.get(
            f"/api/v1/conversations/{conv_id}/history",
            headers={"X-Customer-Id": "cust_001"},
            params={"limit": 15, "offset": offset},
        )
        assert rp.status_code == 200
        body = rp.json()
        total = body["total"]
        all_ids.extend(m["id"] for m in body["items"])
        if not body["has_more"]:
            break
        offset += 15

    assert total == 44
    assert len(all_ids) == 44
    assert len(set(all_ids)) == 44


def test_ops_review_endpoint_derives_actor_and_writes_ops_review_event(api_env):
    client, settings = api_env

    # Direct PENDING_REVIEW -> RESOLVED returns 409
    r_skip = client.post(
        "/api/v1/ops/tickets/TKT202611240001/review",
        headers={"X-Operator-Token": settings.operator_token},
        json={"action": "RESOLVED", "operator_note": "跳过", "request_id": f"rev_{uuid4().hex}"},
    )
    assert r_skip.status_code == 409

    # Approve via operator token (reviewed_by derived server-side as op_tester)
    r_app = client.post(
        "/api/v1/ops/tickets/TKT202611240001/review",
        headers={"X-Operator-Token": settings.operator_token},
        json={"action": "APPROVED", "operator_note": "客户手机13812345678已核实", "request_id": f"rev_{uuid4().hex}"},
    )
    assert r_app.status_code == 200
    body = r_app.json()
    assert body["status"] == "APPROVED"
    assert body["reviewed_by"] == "op_tester"
    assert "138****5678" in (body["operator_note"] or "")

    r_trc = client.get(
        "/api/v1/conversations/conv_seed_001/trace",
        headers={"X-Operator-Token": settings.operator_token},
    )
    assert r_trc.status_code == 200
    assert any(e["event_type"] == "ops_review" for e in r_trc.json()["events"])


def test_ready_detects_readonly_storage(api_env, caplog):
    import logging

    from sqlalchemy import event

    client, _settings = api_env
    ok = client.get("/api/v1/ready")
    assert ok.status_code == 200 and ok.json()["storage_writable"] is True

    # Reads keep working but every new connection rejects writes (read-only storage)
    engine = client.app.state.repo.engine

    @event.listens_for(engine, "connect")
    def _read_only(dbapi_conn, _record):
        dbapi_conn.execute("PRAGMA query_only = ON")

    engine.dispose()

    rr = client.get("/api/v1/ready")
    body = rr.json()
    assert rr.status_code == 503
    assert body["ready"] is False
    assert body["db_ok"] is True
    assert body["storage_writable"] is False
    assert body["detail"] == "STORAGE_READONLY"

    with caplog.at_level(logging.WARNING, logger="ecom_agent.api"):
        rc = client.post(
            "/api/v1/chat",
            headers={"X-Customer-Id": "cust_001"},
            json={"message": "店铺满多少包邮？", "request_id": "req_readonly_0001"},
        )
    assert rc.status_code == 503
    assert rc.json()["detail"] == "STORAGE_UNAVAILABLE"
    commit_logs = [r.getMessage() for r in caplog.records if "chat_commit_failed" in r.getMessage()]
    assert commit_logs, "server must log the failed commit"
    assert "req_readonly_0001" in commit_logs[0]
    assert "phase3_commit" in commit_logs[0]
    assert "Traceback" not in rc.text


def test_after_sales_confirmation_does_not_duplicate_ticket(api_env):
    client, settings = api_env
    headers = {"X-Customer-Id": "cust_001"}
    ops = {"X-Operator-Token": settings.operator_token}
    before = client.get("/api/v1/ops/tickets", headers=ops).json()["total"]

    def chat(message: str, conv_id: str | None = None) -> dict:
        body = {"message": message, "request_id": f"req_{uuid4().hex}"}
        if conv_id:
            body["conversation_id"] = conv_id
        res = client.post("/api/v1/chat", headers=headers, json=body)
        assert res.status_code == 200, res.text
        return res.json()

    t1 = chat("我要退货，订单 ORD20261101002，键盘有划痕")
    conv_id = t1["conversation_id"]
    t2 = chat("尾号 4321，联系方式 13812344321", conv_id)
    assert t2["last_created_ticket"]["status"] == "PENDING_REVIEW"
    assert client.get("/api/v1/ops/tickets", headers=ops).json()["total"] == before + 1

    t3 = chat("确认申请退货", conv_id)
    assert t3["degraded"] is False
    assert t3["last_created_ticket"]["ticket_no"] == t2["last_created_ticket"]["ticket_no"]
    assert t2["last_created_ticket"]["ticket_no"] in t3["reply"]
    assert client.get("/api/v1/ops/tickets", headers=ops).json()["total"] == before + 1

    trace = client.get(
        f"/api/v1/conversations/{conv_id}/trace", headers=headers, params={"turn_no": 3}
    ).json()
    assert not any(
        e["event_type"] == "tool_call" and e["metadata_json"].get("tool_name") == "create_service_ticket"
        for e in trace["events"]
    )
    mine = [
        t
        for t in client.get("/api/v1/ops/tickets", headers=ops, params={"limit": 100}).json()["items"]
        if t["conversation_id"] == conv_id
    ]
    assert len(mine) == 1 and mine[0]["status"] == "PENDING_REVIEW"

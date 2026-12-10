"""Authentication helpers, operator actor derivation, and canonical payload hashing."""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any

from fastapi import Header, HTTPException, status

from ecom_agent.config import AppSettings


def compute_payload_sha256(payload: dict[str, Any]) -> str:
    """Compute canonical deterministic SHA-256 digest of a request payload."""
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def require_customer_id(
    x_customer_id: str | None = Header(default=None, alias="X-Customer-Id"),
) -> str:
    """Validate demo/test buyer identity header (missing -> 401)."""
    if not x_customer_id or not x_customer_id.strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or empty X-Customer-Id header",
        )
    return x_customer_id.strip()


def verify_operator_token(token: str | None, settings: AppSettings) -> str | None:
    """Return derived operator actor_id if token matches, else None."""
    if not token:
        return None
    if hmac.compare_digest(token.strip(), settings.operator_token):
        return settings.operator_actor_id
    return None

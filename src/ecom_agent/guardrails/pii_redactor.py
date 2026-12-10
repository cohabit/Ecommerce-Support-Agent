"""Deterministic PII and secret redaction for logs, DB, exports, and LLM prompts."""

from __future__ import annotations

import re
from typing import Any, Sequence

_MOBILE_RE = re.compile(r"(?<!\d)(1[3-9]\d)\d{4}(\d{4})(?!\d)")
_EMAIL_RE = re.compile(r"([\w.+-])[\w.+-]*@([\w-]+\.[\w.-]+)")
_WECHAT_RE = re.compile(
    r"(?:微信(?:号)?|vx|wechat)\s*[:：]?\s*([A-Za-z][-_A-Za-z0-9]{5,19})",
    re.IGNORECASE,
)
_SK_SECRET_RE = re.compile(r"sk-[A-Za-z0-9_-]{16,}")
_BEARER_SECRET_RE = re.compile(r"Bearer\s+[A-Za-z0-9._-]{8,}", re.IGNORECASE)
_LONG_CARD_RE = re.compile(r"(?<![A-Za-z0-9_-])\d{11,15}(\d{4})(?![A-Za-z0-9_-])")


def redact_text(
    text: str,
    *,
    extra_secrets: Sequence[str] = (),
) -> tuple[str, int]:
    """Redact phones, emails, WeChat IDs, secrets, and long card/ID numbers.

    Returns (redacted_text, total_redactions_count).
    """
    if not text:
        return text, 0

    count = 0
    result = text

    for secret in extra_secrets:
        if secret and len(secret) >= 8 and secret in result:
            occurrences = result.count(secret)
            result = result.replace(secret, "[REDACTED_SECRET]")
            count += occurrences

    result, n = _SK_SECRET_RE.subn("[REDACTED_SECRET]", result)
    count += n

    result, n = _BEARER_SECRET_RE.subn("Bearer [REDACTED_SECRET]", result)
    count += n

    result, n = _WECHAT_RE.subn("[REDACTED_WECHAT]", result)
    count += n

    result, n = _EMAIL_RE.subn(lambda m: f"{m.group(1)}***@{m.group(2)}", result)
    count += n

    result, n = _MOBILE_RE.subn(lambda m: f"{m.group(1)}****{m.group(2)}", result)
    count += n

    result, n = _LONG_CARD_RE.subn(lambda m: f"****{m.group(1)}", result)
    count += n

    return result, count


def redact_dict(
    payload: Any,
    *,
    extra_secrets: Sequence[str] = (),
) -> tuple[Any, int]:
    """Recursively redact strings inside dicts/lists without mutating input."""
    if isinstance(payload, str):
        return redact_text(payload, extra_secrets=extra_secrets)
    if isinstance(payload, list):
        items: list[Any] = []
        total = 0
        for item in payload:
            red_item, cnt = redact_dict(item, extra_secrets=extra_secrets)
            items.append(red_item)
            total += cnt
        return items, total
    if isinstance(payload, dict):
        out: dict[str, Any] = {}
        total = 0
        for k, v in payload.items():
            red_v, cnt = redact_dict(v, extra_secrets=extra_secrets)
            out[k] = red_v
            total += cnt
        return out, total
    return payload, 0


def redact_context_for_llm(
    context_slots: dict[str, Any],
    *,
    extra_secrets: Sequence[str] = (),
) -> dict[str, Any]:
    """Produce a zero-plaintext-PII context summary safe for LLMProvider prompts."""
    redacted, _ = redact_dict(context_slots, extra_secrets=extra_secrets)
    if isinstance(redacted, dict) and redacted.get("contact_info"):
        # Mask any remaining raw contact format as opaque token if not already masked
        contact_val = str(redacted["contact_info"])
        if "****" not in contact_val and "***@" not in contact_val:
            redacted["contact_info"] = "[CONTACT_ON_FILE]"
    return redacted  # type: ignore[return-value]


def contains_plaintext_pii_or_secret(
    text: str,
    *,
    extra_secrets: Sequence[str] = (),
) -> bool:
    """Detect any unredacted phone, email, WeChat ID, API key, or long card number."""
    if not text:
        return False
    for secret in extra_secrets:
        if secret and len(secret) >= 8 and secret in text:
            return True
    if _SK_SECRET_RE.search(text) or _BEARER_SECRET_RE.search(text):
        return True
    if _WECHAT_RE.search(text):
        return True
    # Check unmasked email (exclude already masked x***@...)
    for match in re.finditer(r"[\w.+-]+@[\w-]+\.[\w.-]+", text):
        if "***@" not in match.group(0):
            return True
    if _MOBILE_RE.search(text):
        return True
    if _LONG_CARD_RE.search(text):
        return True
    return False

"""Structured AgentEvent records supporting all 7 observability event types."""

from __future__ import annotations

from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from ecom_agent.guardrails.pii_redactor import redact_dict, redact_text

EventType = Literal[
    "message",
    "handoff",
    "tool_call",
    "tool_output",
    "context_update",
    "guardrail_check",
    "ops_review",
]


class AgentEventRecord(BaseModel):
    """Single immutable observability event emitted during chat or ops review."""

    event_id: str = Field(default_factory=lambda: f"evt_{uuid4().hex}")
    event_type: EventType
    agent_name: str
    content: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)
    latency_ms: int = Field(default=0, ge=0)


class EventCollector:
    """In-memory per-turn collector applying PIIRedactor to all event payloads."""

    def __init__(self, *, extra_secrets: tuple[str, ...] = ()) -> None:
        self._events: list[AgentEventRecord] = []
        self._extra_secrets = extra_secrets

    def record(
        self,
        *,
        event_type: EventType,
        agent_name: str,
        content: str = "",
        metadata: dict[str, Any] | None = None,
        latency_ms: int = 0,
    ) -> AgentEventRecord:
        red_content, _ = redact_text(content, extra_secrets=self._extra_secrets)
        red_meta, _ = redact_dict(metadata or {}, extra_secrets=self._extra_secrets)
        evt = AgentEventRecord(
            event_type=event_type,
            agent_name=agent_name,
            content=red_content,
            metadata=red_meta if isinstance(red_meta, dict) else {},
            latency_ms=max(0, int(latency_ms)),
        )
        self._events.append(evt)
        return evt

    @property
    def events(self) -> list[AgentEventRecord]:
        return list(self._events)

    def to_dicts(self) -> list[dict[str, Any]]:
        return [evt.model_dump() for evt in self._events]

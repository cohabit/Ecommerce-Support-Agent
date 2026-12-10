"""Authoritative PolicyFaqDocument loader and strict metadata validator."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

PolicyCategory = Literal[
    "SHIPPING_SLA",
    "RETURN_7_DAYS",
    "FREIGHT_INSURANCE",
    "INVOICE",
    "WARRANTY",
    "MEMBERSHIP_PROMO",
]

REQUIRED_POLICY_CATEGORIES: tuple[PolicyCategory, ...] = (
    "SHIPPING_SLA",
    "RETURN_7_DAYS",
    "FREIGHT_INSURANCE",
    "INVOICE",
    "WARRANTY",
    "MEMBERSHIP_PROMO",
)


class PolicyFaqLoadError(ValueError):
    """Raised when policy_faq.json fails schema, uniqueness, or coverage validation."""


class PolicyFaqDocument(BaseModel):
    """Authoritative 9-field schema for store policy FAQ documents."""

    doc_id: str = Field(pattern=r"^FAQ-[A-Z]{2,6}-\d{3}$")
    category: PolicyCategory
    title: str = Field(min_length=4, max_length=80)
    question_patterns: list[str] = Field(min_length=1)
    content: str = Field(min_length=15, max_length=1000)
    keywords: list[str] = Field(min_length=2)
    effective_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    version: str = Field(pattern=r"^v\d+\.\d+$")
    applicable_scope: str = Field(min_length=2, max_length=100)


class PolicyFaqHit(BaseModel):
    """Single matched policy document returned by hybrid BM25 retrieval."""

    doc_id: str
    category: PolicyCategory
    title: str
    content: str
    score: float = Field(ge=0.0, le=1.0)
    bm25_raw: float = Field(ge=0.0)
    keyword_overlap: float = Field(ge=0.0, le=1.0)


class SearchPolicyFaqOutput(BaseModel):
    """Structured output returned by PolicyFaqRetriever and search_policy_faq."""

    query: str
    confident: bool
    threshold: float
    hits: list[PolicyFaqHit] = Field(default_factory=list)


def load_policy_faq(
    path: Path,
    *,
    min_docs: int = 30,
    require_all_categories: bool = True,
) -> list[PolicyFaqDocument]:
    """Load and strictly validate policy_faq.json against PolicyFaqDocument."""
    if not path.exists():
        raise PolicyFaqLoadError(f"Policy FAQ file not found: {path}")

    try:
        raw_data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise PolicyFaqLoadError(f"Invalid JSON in policy FAQ file: {exc}") from exc

    if not isinstance(raw_data, list):
        raise PolicyFaqLoadError("Policy FAQ root JSON must be a list")

    docs: list[PolicyFaqDocument] = []
    seen_ids: set[str] = set()

    for idx, item in enumerate(raw_data):
        try:
            doc = PolicyFaqDocument.model_validate(item)
        except ValidationError as exc:
            raise PolicyFaqLoadError(f"Policy entry #{idx} failed schema validation: {exc}") from exc

        if doc.doc_id in seen_ids:
            raise PolicyFaqLoadError(f"Duplicate policy doc_id detected: {doc.doc_id}")
        seen_ids.add(doc.doc_id)
        docs.append(doc)

    if len(docs) < min_docs:
        raise PolicyFaqLoadError(f"Policy FAQ count {len(docs)} is below minimum {min_docs}")

    if require_all_categories:
        present = {doc.category for doc in docs}
        missing = [cat for cat in REQUIRED_POLICY_CATEGORIES if cat not in present]
        if missing:
            raise PolicyFaqLoadError(f"Policy FAQ missing required categories: {missing}")

    return docs

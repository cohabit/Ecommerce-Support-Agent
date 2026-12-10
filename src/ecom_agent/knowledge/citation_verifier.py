"""Strict citation verification and honest out-of-scope refusal enforcement."""

from __future__ import annotations

import re
from dataclasses import dataclass

from ecom_agent.knowledge.faq_loader import SearchPolicyFaqOutput

_CITATION_PATTERN = re.compile(r"\[FAQ:([A-Za-z0-9_-]+)\]")


@dataclass(frozen=True)
class CitationVerificationResult:
    final_answer: str
    valid_citations: list[str]
    hallucinated_citations_removed: list[str]
    auto_completed: bool


def build_honest_refusal_response() -> str:
    """Standard honest refusal guiding user to human support or service ticket."""
    return (
        "抱歉，当前店铺政策库中未检索到该问题的明确依据，无法为您直接确认或承诺。"
        "您可以转接人工客服核实，或提供订单号与手机尾号由我为您创建售后/咨询工单交由运营人员处理。"
    )


def verify_faq_citations(
    draft_answer: str,
    search_output: SearchPolicyFaqOutput,
) -> CitationVerificationResult:
    """Ensure zero hallucinated [FAQ:<doc_id>] tags and 100% citation coverage on hits."""
    if not search_output.confident or not search_output.hits:
        # Strip any accidental citation tags when retrieval had no confident hits
        hallucinated = _CITATION_PATTERN.findall(draft_answer)
        return CitationVerificationResult(
            final_answer=build_honest_refusal_response(),
            valid_citations=[],
            hallucinated_citations_removed=hallucinated,
            auto_completed=False,
        )

    allowed_ids = {hit.doc_id for hit in search_output.hits}
    hallucinated: list[str] = []
    valid_seen: list[str] = []

    def _replace_tag(match: re.Match[str]) -> str:
        doc_id = match.group(1)
        if doc_id in allowed_ids:
            if doc_id not in valid_seen:
                valid_seen.append(doc_id)
            return match.group(0)
        hallucinated.append(doc_id)
        return ""

    cleaned = _CITATION_PATTERN.sub(_replace_tag, draft_answer).strip()
    cleaned = re.sub(r"\s{2,}", " ", cleaned)

    auto_completed = False
    if not valid_seen:
        top_doc_id = search_output.hits[0].doc_id
        cleaned = f"{cleaned} [FAQ:{top_doc_id}]".strip()
        valid_seen.append(top_doc_id)
        auto_completed = True

    return CitationVerificationResult(
        final_answer=cleaned,
        valid_citations=valid_seen,
        hallucinated_citations_removed=hallucinated,
        auto_completed=auto_completed,
    )

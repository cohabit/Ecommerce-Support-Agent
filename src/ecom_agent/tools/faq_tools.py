"""Read-only policy FAQ retrieval tool wrapper."""

from __future__ import annotations

from ecom_agent.knowledge.bm25_retriever import PolicyFaqRetriever
from ecom_agent.tools.validator import SearchPolicyFaqInput, SearchPolicyFaqOutput


def execute_search_policy_faq(
    retriever: PolicyFaqRetriever,
    params: SearchPolicyFaqInput,
) -> SearchPolicyFaqOutput:
    """Execute hybrid BM25 + keyword search over validated local policy documents."""
    return retriever.search(params.query, top_k=params.top_k)

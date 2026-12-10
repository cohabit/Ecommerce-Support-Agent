"""FastAPI application factory for single-worker SQLite WAL deployment."""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from ecom_agent.api.routes import log_event, router
from ecom_agent.config import AppSettings
from ecom_agent.db import EcomRepository, create_sqlite_engine, seed_database
from ecom_agent.knowledge import PolicyFaqRetriever, load_policy_faq
from ecom_agent.runtime.llm_provider import (
    DeterministicRuleProvider,
    LLMProvider,
    OpenAICompatibleProvider,
)
from ecom_agent.runtime.orchestrator import AgentOrchestrator
from ecom_agent.tools.registry import build_default_tool_registry


def create_app(
    settings: AppSettings | None = None,
    *,
    provider_override: LLMProvider | None = None,
    seed_on_startup: bool = True,
) -> FastAPI:
    """Build configured FastAPI instance with single-writer repository and orchestrator."""
    cfg = settings or AppSettings()
    if cfg.database_url.startswith("sqlite:///"):
        db_path = Path(cfg.database_url.removeprefix("sqlite:///"))
        db_path.parent.mkdir(parents=True, exist_ok=True)

    engine = create_sqlite_engine(cfg.database_url)
    repo = EcomRepository(engine)
    try:
        if seed_on_startup:
            seed_database(repo, cfg.seed_catalog_orders_path)
        else:
            repo.create_schema()
    except Exception as exc:
        # Fail fast with a redacted structured log when the DB path is not writable
        log_event(
            "startup_storage_failed",
            level=logging.ERROR,
            stage="startup_seed",
            exc_type=type(exc).__name__,
            detail_redacted=str(exc)[:300],
        )
        raise

    storage_writable, storage_error = repo.check_storage_writable()
    if not storage_writable:
        log_event(
            "startup_storage_not_writable",
            stage="startup_probe",
            exc_type=storage_error or "UnknownError",
        )

    docs = load_policy_faq(cfg.policy_faq_path)
    faq_retriever = PolicyFaqRetriever(docs)
    registry = build_default_tool_registry(repo, faq_retriever)

    fallback = DeterministicRuleProvider()
    if provider_override is not None:
        primary: LLMProvider = provider_override
    elif cfg.llm_mode == "online" and cfg.llm_api_key:
        primary = OpenAICompatibleProvider(
            base_url=cfg.llm_base_url,
            api_key=cfg.llm_api_key,
            model=cfg.llm_model,
            timeout_seconds=cfg.llm_timeout_seconds,
            max_retries=cfg.llm_max_retries,
        )
    else:
        primary = fallback

    orchestrator = AgentOrchestrator(
        registry=registry,
        provider=primary,
        fallback_provider=fallback,
        settings=cfg,
    )

    fastapi_app = FastAPI(
        title="Ecommerce-Support-Agent API",
        version="0.1.0",
    )
    fastapi_app.state.settings = cfg
    fastapi_app.state.repo = repo
    fastapi_app.state.orchestrator = orchestrator
    fastapi_app.state.knowledge_loaded = len(docs) >= 30
    fastapi_app.state.storage_writable = storage_writable

    @fastapi_app.exception_handler(Exception)
    async def _unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        log_event(
            "unhandled_exception",
            level=logging.ERROR,
            extra_secrets=tuple(s for s in (cfg.llm_api_key, cfg.operator_token) if s),
            stage="unhandled",
            exc_type=type(exc).__name__,
            path=request.url.path,
            request_id=request.headers.get("x-request-id", ""),
            detail_redacted=str(exc)[:300],
        )
        return JSONResponse(status_code=500, content={"detail": "INTERNAL_SERVER_ERROR"})

    fastapi_app.include_router(router)
    return fastapi_app


app = create_app()

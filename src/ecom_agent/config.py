"""Application settings and path resolution for Ecommerce-Support-Agent."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

MIN_PRODUCTION_OPERATOR_TOKEN_LENGTH = 24
_WEAK_OPERATOR_TOKENS = frozenset(
    {
        "",
        "dev-operator-token-change-me",
        "change-me-in-production",
        "changeme",
        "admin",
        "password",
        "secret",
        "test",
    }
)


def get_project_root() -> Path:
    """Return the repository root directory containing pyproject.toml."""
    return Path(__file__).resolve().parents[2]


class AppSettings(BaseSettings):
    """Runtime configuration enforcing safe offline defaults and hard bounds."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: Literal["development", "test", "production"] = "development"
    database_url: str = "sqlite:///./data/ecom_support.db"
    llm_mode: Literal["offline", "online"] = "offline"
    llm_base_url: str = "https://api.openai.com/v1"
    llm_api_key: str = ""
    llm_model: str = "gpt-4o-mini"
    llm_timeout_seconds: float = Field(default=12.0, gt=0.0, le=15.0)
    llm_max_retries: int = Field(default=2, ge=0, le=2)
    operator_token: str = "dev-operator-token-change-me"
    operator_actor_id: str = "op_admin"
    api_host: str = "127.0.0.1"
    api_port: int = Field(default=8000, ge=1, le=65535)
    api_base_url: str = "http://127.0.0.1:8000"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    @field_validator("llm_timeout_seconds")
    @classmethod
    def _validate_timeout(cls, value: float) -> float:
        if value > 15.0:
            raise ValueError("llm_timeout_seconds must not exceed 15.0 seconds")
        return value

    @field_validator("llm_max_retries")
    @classmethod
    def _validate_retries(cls, value: int) -> int:
        if value > 2:
            raise ValueError("llm_max_retries must not exceed 2")
        return value

    @model_validator(mode="after")
    def _validate_production_security(self) -> AppSettings:
        if self.app_env == "production":
            token = self.operator_token.strip()
            lowered = token.lower()
            if (
                not token
                or lowered in _WEAK_OPERATOR_TOKENS
                or "change-me" in lowered
                or len(token) < MIN_PRODUCTION_OPERATOR_TOKEN_LENGTH
            ):
                raise ValueError(
                    "In production mode, OPERATOR_TOKEN must be explicitly set to a strong non-default token (>= 24 characters)"
                )
        return self

    @property
    def policy_faq_path(self) -> Path:
        return get_project_root() / "data" / "policy_faq.json"

    @property
    def seed_catalog_orders_path(self) -> Path:
        return get_project_root() / "data" / "seed_catalog_orders.json"

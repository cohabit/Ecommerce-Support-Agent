"""FastAPI service package exposing the 9 /api/v1/* endpoints."""

from ecom_agent.api.app import app, create_app

__all__ = ["app", "create_app"]

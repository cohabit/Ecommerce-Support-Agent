"""Enforce offline isolation in pytest even when a local .env has online keys."""

from __future__ import annotations

import os

os.environ["APP_ENV"] = "test"
os.environ["LLM_MODE"] = "offline"
os.environ["LLM_API_KEY"] = ""

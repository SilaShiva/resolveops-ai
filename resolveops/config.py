"""Central configuration. Everything is env-driven (12-factor); defaults keep
local deterministic demo mode working with zero credentials."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- app ---
    app_name: str = "ResolveOps AI"
    environment: str = "local"  # local | ci | staging | prod
    debug: bool = True

    # --- database ---
    database_url: str = f"sqlite+aiosqlite:///{REPO_ROOT / 'data' / 'resolveops.db'}"
    # compose path: postgresql+asyncpg://resolveops:resolveops@db:5432/resolveops

    # --- auth ---
    jwt_secret: str = "dev-only-secret-change-in-prod"
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 480
    access_token_expire_minutes: int = 480

    # --- model gateway ---
    llm_provider: str = "mock"  # mock | openai | anthropic
    openai_api_key: str | None = None
    anthropic_api_key: str | None = None
    openai_base_url: str | None = None
    model_routing_fast: str = "gpt-4o-mini"
    model_routing_capable: str = "gpt-4o"
    token_budget_per_case: int = 60_000
    max_tool_calls_per_case: int = 24

    # --- agent runtime ---
    agent_step_timeout_seconds: float = 30.0
    agent_max_retries: int = 2

    # --- approvals ---
    approval_token_ttl_seconds: int = 900
    auto_approve_low_risk: bool = True
    refund_auto_approval_limit_cents: int = 0  # 0 => all refunds need approval

    # --- data ---
    seed: int = 42
    dataset_size: str = "demo"  # tiny | demo | full (10k customers/50k orders)

    # --- observability ---
    log_level: str = "INFO"
    otel_exporter: str = "none"  # none | otlp
    otel_endpoint: str | None = None
    trace_to_db: bool = True


@lru_cache
def get_settings() -> Settings:
    return Settings()

"""Gateway facade: routing, budgets, fallback, health."""

from __future__ import annotations

from typing import Any

from resolveops.config import get_settings
from resolveops.model_gateway.gateway import LLMStep, MockProvider, Provider, cost_micro_usd

# task -> (routing slot, fallback slot)
TASK_ROUTING = {
    "classify": "fast",
    "plan": "fast",
    "resolve": "capable",
    "respond": "capable",
}


class BudgetExceeded(Exception):
    pass


class ModelGateway:
    """Routes tasks to providers with fallback + budget accounting."""

    def __init__(self, providers: dict[str, Provider] | None = None) -> None:
        settings = get_settings()
        if providers is not None:
            self.providers = providers
        else:
            self.providers: dict[str, Provider] = {"mock": MockProvider(seed=settings.seed)}
            if settings.llm_provider == "openai" and settings.openai_api_key:
                from resolveops.model_gateway.providers import OpenAIProvider

                self.providers["openai"] = OpenAIProvider(
                    settings.openai_api_key, base_url=settings.openai_base_url)
            if settings.llm_provider == "anthropic" and settings.anthropic_api_key:
                from resolveops.model_gateway.providers import AnthropicProvider

                self.providers["anthropic"] = AnthropicProvider(settings.anthropic_api_key)
        self._active: str | None = None

    @property
    def active_provider_name(self) -> str:
        return self._active or "mock"

    def _pick(self, task: str) -> Provider:
        settings = get_settings()
        primary = settings.llm_provider
        if primary in self.providers:
            self._active = primary
            return self.providers[primary]
        return self.providers["mock"]  # deterministic fallback

    async def step(self, task: str, messages: list[dict], tools_catalog: list[dict],
                   case_ctx: dict, budget_state: dict | None = None) -> LLMStep:
        settings = get_settings()
        provider = self._pick(task)

        # budget enforcement (per case)
        if budget_state is not None:
            spent = budget_state.get("token_in", 0) + budget_state.get("token_out", 0)
            if spent > settings.token_budget_per_case:
                raise BudgetExceeded(
                    f"token budget {settings.token_budget_per_case} exceeded ({spent})")

        step = await provider.step(messages, tools_catalog, task, case_ctx)

        if budget_state is not None:
            budget_state["token_in"] = budget_state.get("token_in", 0) + step.token_in
            budget_state["token_out"] = budget_state.get("token_out", 0) + step.token_out
            budget_state["cost_usd_micro"] = budget_state.get("cost_usd_micro", 0) + step.cost_usd_micro
        return step

    async def health(self) -> dict[str, Any]:
        out = {}
        for name, p in self.providers.items():
            try:
                out[name] = await p.health()
            except Exception:  # noqa: BLE001
                out[name] = False
        return out

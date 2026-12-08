"""Provider-neutral settings and OpenAI-compatible API boundary."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class ProviderProfile:
    provider_id: str
    label: str
    default_base_url: str | None
    default_api_key_env: str
    requires_api_key: bool = True


PROVIDER_PROFILES: dict[str, ProviderProfile] = {
    "openai": ProviderProfile("openai", "OpenAI", None, "OPENAI_API_KEY"),
    "openrouter": ProviderProfile(
        "openrouter", "OpenRouter", "https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"
    ),
    "deepseek": ProviderProfile(
        "deepseek", "DeepSeek", "https://api.deepseek.com", "DEEPSEEK_API_KEY"
    ),
    # Claude through Anthropic's OpenAI-compatible endpoint (chat completions only). Intended by Anthropic for
    # testing and comparing models, which is how this project uses it.
    "anthropic": ProviderProfile(
        "anthropic", "Anthropic Claude", "https://api.anthropic.com/v1/", "ANTHROPIC_API_KEY"
    ),
    "ollama": ProviderProfile(
        "ollama", "Ollama (local)", "http://127.0.0.1:11434/v1", "OLLAMA_API_KEY", False
    ),
    "custom": ProviderProfile(
        "custom", "Custom OpenAI-compatible", None, "DIGITAL_PROFESSOR_API_KEY"
    ),
}


@dataclass(frozen=True, slots=True)
class ProviderConfiguration:
    provider: str
    model: str
    base_url: str | None
    api_key_env: str
    input_cost_per_million: float | None
    output_cost_per_million: float | None

    @classmethod
    def from_environment(cls) -> "ProviderConfiguration":
        provider = os.getenv("DIGITAL_PROFESSOR_PROVIDER", "openai").strip().lower()
        profile = provider_profile(provider)
        base_url = os.getenv("DIGITAL_PROFESSOR_BASE_URL") or profile_base_url(profile)
        key_env = (os.getenv("DIGITAL_PROFESSOR_API_KEY_ENV") or "").strip() or profile.default_api_key_env
        # Legacy .env files sometimes still select OPENAI_API_KEY after switching hosts.
        # Preserve custom aliases and gateway configurations; on a stock provider endpoint
        # prefer its configured credential over another provider's reserved variable.
        stock_url = profile.default_base_url or "https://api.openai.com/v1"
        uses_stock_endpoint = (base_url or stock_url).rstrip("/") == stock_url.rstrip("/")
        selects_other_provider_key = any(
            p.provider_id not in (provider, "custom") and p.default_api_key_env == key_env
            for p in PROVIDER_PROFILES.values()
        )
        if (
            provider != "custom"
            and uses_stock_endpoint
            and selects_other_provider_key
            and os.getenv(profile.default_api_key_env)
        ):
            key_env = profile.default_api_key_env
        return cls(
            provider=provider,
            model=os.getenv("DIGITAL_PROFESSOR_MODEL", "gpt-4.1-mini"),
            base_url=base_url,
            api_key_env=key_env,
            input_cost_per_million=_optional_float(
                os.getenv("DIGITAL_PROFESSOR_INPUT_COST_PER_MILLION")
            ),
            output_cost_per_million=_optional_float(
                os.getenv("DIGITAL_PROFESSOR_OUTPUT_COST_PER_MILLION")
            ),
        )

    @property
    def api_key(self) -> str | None:
        value = os.getenv(self.api_key_env)
        if value:
            return value
        if not provider_profile(self.provider).requires_api_key:
            return "local-provider"
        return None

    @property
    def requires_api_key(self) -> bool:
        return provider_profile(self.provider).requires_api_key


def profile_base_url(profile: ProviderProfile) -> str | None:
    """The endpoint for a provider: ``<PROVIDER>_BASE_URL`` (for example ``DEEPSEEK_BASE_URL`` for a
    company-hosted DeepSeek deployment) when set, otherwise the profile default."""
    return os.getenv(f"{profile.provider_id.upper()}_BASE_URL") or profile.default_base_url


def fixed_temperature(model: str) -> bool:
    """Recent Claude models reject a temperature below 1, so none is sent to them."""
    return "claude" in model.lower()


def provider_profile(provider: str) -> ProviderProfile:
    normalized = provider.strip().lower()
    if normalized not in PROVIDER_PROFILES:
        supported = ", ".join(PROVIDER_PROFILES)
        raise ValueError(f"Unsupported provider {provider!r}. Choose one of: {supported}.")
    return PROVIDER_PROFILES[normalized]


def configuration_for_provider(
    *,
    provider: str,
    model: str,
    base_url: str | None = None,
    input_cost_per_million: float | None = None,
    output_cost_per_million: float | None = None,
) -> ProviderConfiguration:
    profile = provider_profile(provider)
    selected_base_url = (
        base_url.strip() if base_url and base_url.strip() else profile_base_url(profile)
    )
    if profile.provider_id == "custom" and not selected_base_url:
        raise ValueError("A base URL is required for a custom provider.")
    if not model.strip():
        raise ValueError("A model/version identifier is required.")
    return ProviderConfiguration(
        provider=profile.provider_id,
        model=model.strip(),
        base_url=selected_base_url,
        api_key_env=profile.default_api_key_env,
        input_cost_per_million=input_cost_per_million,
        output_cost_per_million=output_cost_per_million,
    )


def provider_catalog() -> list[dict[str, Any]]:
    return [
        {
            "id": profile.provider_id,
            "label": profile.label,
            "default_base_url": profile_base_url(profile),
            "api_key_env": profile.default_api_key_env,
            "requires_api_key": profile.requires_api_key,
        }
        for profile in PROVIDER_PROFILES.values()
    ]


@dataclass(frozen=True, slots=True)
class GenerationResult:
    text: str
    model: str
    latency_ms: int
    input_tokens: int | None
    output_tokens: int | None
    estimated_cost_usd: float | None = None
    finish_reason: str | None = None


class OpenAICompatibleProvider:
    def __init__(self, config: ProviderConfiguration) -> None:
        self.config = config

    def _client(self):
        from openai import OpenAI

        if not self.config.api_key:
            raise RuntimeError(
                f"No key found in {self.config.api_key_env}; add it to .env and restart the server."
            )
        # Anthropic's endpoint needs its API version header for some routes (model listing); chat works without.
        headers = {"anthropic-version": "2023-06-01"} if self.config.provider == "anthropic" else None
        return OpenAI(api_key=self.config.api_key, base_url=self.config.base_url, timeout=25,
                      default_headers=headers)

    def client(self):
        """Build the configured SDK client for compatible feature adapters."""
        return self._client()

    def test_connection(self) -> dict[str, Any]:
        started = time.perf_counter()
        try:
            models = self._client().models.list()
            ids = sorted({item.id for item in models.data})
            return {
                "ok": True,
                "message": "Provider authentication succeeded.",
                "model_configured": self.config.model,
                "models": ids,
                "latency_ms": round((time.perf_counter() - started) * 1000),
                "pricing_configured": self.config.input_cost_per_million is not None
                and self.config.output_cost_per_million is not None,
                "provider": self.config.provider,
                "configured_model_available": self.config.model in ids,
            }
        except Exception as error:
            return {
                "ok": False,
                "message": str(error),
                "model_configured": self.config.model,
                "models": [],
                "latency_ms": round((time.perf_counter() - started) * 1000),
                "pricing_configured": self.config.input_cost_per_million is not None
                and self.config.output_cost_per_million is not None,
                "provider": self.config.provider,
                "configured_model_available": False,
            }

    def generate(self, *, system: str, messages: list[dict[str, str]]) -> GenerationResult:
        return self._generate(system=system, messages=messages, json_mode=False)

    def generate_json(
        self, *, system: str, messages: list[dict[str, str]]
    ) -> GenerationResult:
        """Request a JSON-object response for structured generation tasks."""
        return self._generate(system=system, messages=messages, json_mode=True)

    def _generate(
        self,
        *,
        system: str,
        messages: list[dict[str, str]],
        json_mode: bool,
    ) -> GenerationResult:
        started = time.perf_counter()
        options: dict[str, Any] = {} if fixed_temperature(self.config.model) else {"temperature": 0.2}
        if json_mode:
            options["response_format"] = {"type": "json_object"}
        response = self._client().chat.completions.create(
            model=self.config.model,
            messages=[{"role": "system", "content": system}, *messages],
            **options,
        )
        usage = response.usage
        input_tokens = getattr(usage, "prompt_tokens", None)
        output_tokens = getattr(usage, "completion_tokens", None)
        choice = response.choices[0]
        return GenerationResult(
            text=choice.message.content or "",
            model=self.config.model,
            latency_ms=round((time.perf_counter() - started) * 1000),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            estimated_cost_usd=_estimate_cost(
                input_tokens,
                output_tokens,
                self.config.input_cost_per_million,
                self.config.output_cost_per_million,
            ),
            finish_reason="refusal" if getattr(choice.message, "refusal", None) else getattr(choice, "finish_reason", None),
        )


def _optional_float(value: str | None) -> float | None:
    if value is None or not value.strip():
        return None
    try:
        number = float(value)
    except ValueError as error:
        raise ValueError(f"Invalid provider pricing value: {value!r}") from error
    if number < 0:
        raise ValueError("Provider pricing values cannot be negative.")
    return number


def _estimate_cost(
    input_tokens: int | None,
    output_tokens: int | None,
    input_rate: float | None,
    output_rate: float | None,
) -> float | None:
    if None in {input_tokens, output_tokens, input_rate, output_rate}:
        return None
    return round(
        (input_tokens or 0) * (input_rate or 0) / 1_000_000
        + (output_tokens or 0) * (output_rate or 0) / 1_000_000,
        8,
    )

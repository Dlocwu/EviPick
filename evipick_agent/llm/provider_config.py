from __future__ import annotations

import os
from dataclasses import dataclass
from typing import (
    Dict,
    Mapping,
    Optional,
)

from .transport import Transport
from .providers import (
    AnthropicProvider,
    BaseLLMProvider,
    OpenAICompatibleProvider,
    OpenAIProvider,
)


@dataclass(frozen=True)
class ProviderDefaults:
    api_key_env: str
    base_url: str
    model: str


PROVIDER_DEFAULTS: Dict[str, ProviderDefaults] = {
    "openai": ProviderDefaults("OPENAI_API_KEY", "https://api.openai.com/v1", "gpt-5.5"),
    "deepseek": ProviderDefaults("DEEPSEEK_API_KEY", "https://api.deepseek.com", "deepseek-v4-flash"),
    "anthropic": ProviderDefaults("ANTHROPIC_API_KEY", "https://api.anthropic.com", "claude-sonnet-5"),
    "glm": ProviderDefaults("GLM_API_KEY", "https://open.bigmodel.cn/api/paas/v4", "glm-5.3"),
}


@dataclass(frozen=True)
class LLMConfig:
    provider: str
    api_key: str
    model: str
    base_url: str
    timeout_seconds: float = 60.0

    def __post_init__(self) -> None:
        if self.provider not in PROVIDER_DEFAULTS:
            raise ValueError(
                "unsupported provider %r; expected one of: %s"
                % (self.provider, ", ".join(sorted(PROVIDER_DEFAULTS)))
            )
        if not self.api_key:
            raise ValueError("missing API key for provider %s" % self.provider)
        if not self.model:
            raise ValueError("model must not be empty")
        if not self.base_url.startswith("https://"):
            raise ValueError("LLM base_url must use HTTPS")


def load_llm_config(environ: Optional[Mapping[str, str]] = None) -> LLMConfig:
    env = os.environ if environ is None else environ
    provider = env.get("EVIPICK_LLM_PROVIDER", "openai").strip().lower()
    defaults = PROVIDER_DEFAULTS.get(provider)
    if defaults is None:
        raise ValueError("unsupported EVIPICK_LLM_PROVIDER: %s" % provider)
    api_key = env.get(defaults.api_key_env, "").strip()
    if provider == "glm" and not api_key:
        api_key = env.get("ZHIPUAI_API_KEY", "").strip()
    return LLMConfig(
        provider=provider,
        api_key=api_key,
        model=env.get("EVIPICK_LLM_MODEL", defaults.model).strip(),
        base_url=env.get("EVIPICK_LLM_BASE_URL", defaults.base_url).strip(),
        timeout_seconds=float(env.get("EVIPICK_LLM_TIMEOUT_SECONDS", "60")),
    )


def has_llm_credentials(environ: Optional[Mapping[str, str]] = None) -> bool:
    """返回自动模式是否可以启用当前配置的模型服务。"""
    env = os.environ if environ is None else environ
    provider = env.get("EVIPICK_LLM_PROVIDER", "openai").strip().lower()
    defaults = PROVIDER_DEFAULTS.get(provider)
    if defaults is None:
        return False
    if env.get(defaults.api_key_env, "").strip():
        return True
    return provider == "glm" and bool(env.get("ZHIPUAI_API_KEY", "").strip())


def create_provider(
    config: LLMConfig, transport: Optional[Transport] = None
) -> BaseLLMProvider:
    kwargs = {
        "api_key": config.api_key,
        "model": config.model,
        "base_url": config.base_url,
        "timeout_seconds": config.timeout_seconds,
        "transport": transport,
    }
    if config.provider == "openai":
        return OpenAIProvider(**kwargs)
    if config.provider == "anthropic":
        return AnthropicProvider(**kwargs)
    return OpenAICompatibleProvider(config.provider, **kwargs)

import litellm

from pr_agent.algo import (
    GPT6_MODELS,
    GPT6_OPENROUTER_ROUTING_SUFFIXES,
    GPT6_SOL_TIER_MODELS,
    normalize_litellm_model,
)
from pr_agent.algo.ai_handlers.cloud_auth import (
    AWS_REQUEST_PROVIDERS,
    OPENAI_COMPATIBLE_REQUEST_PROVIDERS,
    PROVIDER_API_KEY_ENV_VARS,
    PROVIDER_SETTING_ALIASES,
    _is_openai_compatible_request_provider,
)


def _strip_openai_azure_prefixes(model: str) -> str:
    """Strip stacked OpenAI/Azure routing prefixes, which Azure mode can prepend to a configured one."""
    while model.startswith(("openai/", "azure/")):
        model = model.removeprefix("openai/").removeprefix("azure/")
    return model


class RoutingMixin:
    def _resolve_request_provider(self, model: str) -> str | None:
        """Resolve the LiteLLM provider after PR-Agent has normalized the model name."""
        if not isinstance(model, str) or not model:
            return None
        provider_cache = getattr(self, "_request_provider_cache", None)
        if provider_cache is None:
            provider_cache = self._request_provider_cache = {}
        if model in provider_cache:
            return provider_cache[model]
        transport_provider = None
        if "/" in model:
            transport_provider = model.split("/", 1)[0]
            provider = PROVIDER_SETTING_ALIASES.get(transport_provider, transport_provider)
            provider_params = getattr(self, "_provider_request_params", {})
            if (
                provider in provider_params
                or provider in PROVIDER_API_KEY_ENV_VARS
                or provider in AWS_REQUEST_PROVIDERS
                or provider in OPENAI_COMPATIBLE_REQUEST_PROVIDERS
                or _is_openai_compatible_request_provider(provider)
                or provider in getattr(litellm, "provider_list", ())
                or provider in ("azure", "databricks", "openai", "vertex_ai")
            ):
                resolved_provider = provider
            else:
                resolved_provider = None
        else:
            try:
                _, transport_provider, _, _ = litellm.get_llm_provider(model=model)
                resolved_provider = PROVIDER_SETTING_ALIASES.get(transport_provider, transport_provider)
            except litellm.BadRequestError:
                if model.startswith("claude"):
                    resolved_provider = "anthropic"
                elif model.startswith("command"):
                    resolved_provider = "cohere_chat"
                else:
                    resolved_provider = "openai"
                transport_provider = resolved_provider
        provider_cache[model] = resolved_provider
        transport_provider_cache = getattr(self, "_request_transport_provider_cache", None)
        if transport_provider_cache is None:
            transport_provider_cache = self._request_transport_provider_cache = {}
        transport_provider_cache[model] = transport_provider
        return resolved_provider

    def _resolve_configured_request_provider(self, model: str | None, custom_llm_provider: str) -> str | None:
        """Resolve the request provider, preferring an explicit custom provider over model inference."""
        if custom_llm_provider:
            return PROVIDER_SETTING_ALIASES.get(custom_llm_provider, custom_llm_provider)
        return self._resolve_request_provider(model)

    @staticmethod
    def _request_deployment_id(
        routed_model: str, request_provider: str | None, configured_deployment_id: str | None,
    ) -> str | None:
        """Return the Azure deployment ID only for Azure chat requests."""
        if request_provider == "azure" and not routed_model.startswith("azure_text/"):
            return configured_deployment_id
        return None

    def _resolve_request_transport_provider(self, model: str) -> str | None:
        """Resolve the unaliased provider LiteLLM uses to select a transport."""
        self._resolve_request_provider(model)
        return getattr(self, "_request_transport_provider_cache", {}).get(model)

    def _route_model(self, model: str, deployment_id: str | None) -> str:
        """Apply provider routing shared by regular calls and health probes."""
        if model.startswith("azure_text/") and deployment_id:
            return f"azure_text/{deployment_id}"
        if self.azure:
            if "/" not in model:
                return "azure/" + model
            provider, model_name = model.split("/", 1)
            if provider == "azure_text" or provider == "openai" or PROVIDER_SETTING_ALIASES.get(provider) == "openai":
                azure_provider = "azure_text" if provider in ("text-completion-openai", "azure_text") else "azure"
                if azure_provider == "azure_text" and deployment_id:
                    model_name = deployment_id
                return f"{azure_provider}/{model_name}"
        return model

    def _route_model_for_request(
        self,
        model: str,
        custom_llm_provider: str,
        deployment_id: str | None,
    ) -> str:
        """Apply automatic routing while preserving explicit custom-provider model IDs."""
        if not custom_llm_provider:
            model = self._route_model(model, deployment_id)
        elif deployment_id and (custom_llm_provider == "azure_text" or model.startswith("azure_text/")):
            model = f"azure_text/{deployment_id}"
        return normalize_litellm_model(model, custom_llm_provider)

    @staticmethod
    def _canonical_openrouter_model(model: str, provider: str | None) -> str | None:
        """Return an OpenRouter-prefixed model for request-control matching.

        The LiteLLM provider is resolved from the first ``/`` segment, so a model
        routed through an OpenAI-compatible gateway that forwards to OpenRouter
        (e.g. ``openai/openrouter/<slug>`` hitting ``127.0.0.1:20128``) resolves
        to ``openai`` and the OpenRouter request controls would be skipped. Detect
        the ``openrouter/`` segment anywhere in the model string so
        ``provider.data_collection`` and the other controls still apply.
        """
        if not isinstance(model, str) or not model:
            return None
        has_openrouter_segment = model.startswith("openrouter/") or "/openrouter/" in model
        if provider != "openrouter" and not has_openrouter_segment:
            return None
        if model.startswith("openrouter/"):
            return model
        idx = model.rfind("openrouter/")
        if idx != -1:
            # Canonicalize to ``openrouter/<rest>`` so downstream
            # ``startswith("openrouter/")`` checks keep working.
            return "openrouter/" + model[idx + len("openrouter/"):]
        return f"openrouter/{model}"

    @staticmethod
    def _gpt6_model_name(model: str) -> str | None:
        """Return the supported native GPT-6 model name without changing gateway model IDs."""
        if model.startswith(("azure_ai/", "aiohttp_openai/")):
            provider_model = model.split("/", 1)[1].removesuffix("_thinking")
            return provider_model if provider_model in GPT6_SOL_TIER_MODELS else None
        model = _strip_openai_azure_prefixes(model).removesuffix("_thinking")
        return model if model in GPT6_MODELS else None

    @classmethod
    def _output_token_limit_param(cls, model: str, provider: str | None = None) -> str:
        """Return the completion-limit parameter used by the normalized request model."""
        if provider in ("azure_text", "text-completion-openai"):
            return "max_tokens"
        if (
            provider not in (None, "openai", "azure", "azure_ai", "openrouter")
            and cls._gpt6_model_name(model) in GPT6_SOL_TIER_MODELS
        ):
            return "max_tokens"
        if model.startswith("openrouter/"):
            return (
                "max_completion_tokens"
                if cls._gpt6_model_name(model.removeprefix("openrouter/")) == "gpt-6-astra"
                else "max_tokens"
            )
        return "max_completion_tokens" if cls._gpt6_model_name(model) else "max_tokens"

    @staticmethod
    def _is_gpt5_model(model: str) -> bool:
        """Return whether a routed model belongs to the GPT-5 family."""
        model_base = _strip_openai_azure_prefixes(model.removeprefix("openrouter/"))
        return model_base.startswith("gpt-5")

    def _normalize_gpt5_model_for_request(self, model: str, user_model: str, custom_llm_provider: str) -> str:
        """Normalize GPT-5/GPT-6 suffixes and prefixes before request parameters are selected."""
        if model.startswith("openrouter/") or custom_llm_provider == "openrouter":
            routed_model = model.removeprefix("openrouter/")
            if routed_model.endswith(GPT6_OPENROUTER_ROUTING_SUFFIXES):
                routed_model = routed_model.rsplit(":", 1)[0]
            gpt6_model = self._gpt6_model_name(routed_model)
            if gpt6_model:
                if custom_llm_provider not in ("", "openrouter") and gpt6_model in GPT6_SOL_TIER_MODELS:
                    return model
                return model.replace("_thinking", "", 1)
            if model.startswith("openrouter/"):
                return model
        if custom_llm_provider and (
            custom_llm_provider in ("azure_text", "text-completion-openai")
            or self._resolve_configured_request_provider(model, custom_llm_provider) not in (
                "openai", "azure", "azure_ai"
            )
        ) and self._gpt6_model_name(model) in GPT6_SOL_TIER_MODELS:
            return model
        if (
            model.startswith(("azure_ai/", "aiohttp_openai/"))
            and self._gpt6_model_name(model) in GPT6_SOL_TIER_MODELS
        ):
            return model.replace("_thinking", "")
        model_base = _strip_openai_azure_prefixes(model)
        if not model_base.startswith("gpt-5") and model_base.removesuffix("_thinking") not in GPT6_MODELS:
            return model
        if custom_llm_provider:
            return model.replace("_thinking", "")
        if self.azure or user_model.startswith("azure/"):
            provider_prefix = "azure/"
        else:
            provider_prefix = "openai/"
        return provider_prefix + model_base.replace("_thinking", "")

    def _bedrock_model_id_for(self, model):
        """Return litellm.model_id only for the model it was configured for (config.model).

        Fallback models must not be sent to the primary model's inference profile.
        """
        model_ids = getattr(self, "_bedrock_model_ids", None) or {}
        if isinstance(model, str) and model_ids.get(model):
            return model_ids[model]
        model_id = getattr(self, "_bedrock_model_id", None)
        if model_id and model == getattr(self, "_configured_model", None):
            return model_id
        return None

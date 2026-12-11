"""Provider credentials, request params and transport plumbing for the LiteLLM handler.

Split out of ``litellm_request`` (R1.2b) to keep every module within the
800-line module invariant. Methods are moved verbatim; ``RequestMixin`` keeps
its name and inherits ``MessagesMixin`` from ``litellm_messages`` so the
handler's MRO still contains every mixin class.
"""

import asyncio
import json
import os

import aiohttp
import litellm
import openai

try:
    from litellm.llms.bedrock_mantle.common_utils import MANTLE_HOST_RE
except ImportError:
    MANTLE_HOST_RE = None

try:
    from litellm.llms.openai_like.json_loader import JSONProviderRegistry
except ImportError:
    JSONProviderRegistry = None

from pr_agent.algo.ai_handlers.cloud_auth import (
    AWS_REQUEST_PROVIDERS,
    DUMMY_LITELLM_API_KEY,
    LITELLM_AWS_CREDENTIAL_SELECTOR_ENV_VARS,
    MANAGED_AUTH_REQUEST_PROVIDERS,
    OPENAI_COMPATIBLE_REQUEST_PROVIDERS,
    PROVIDER_API_BASE_ENV_VARS,
    PROVIDER_API_KEY_ENV_VARS,
    PROVIDER_ROUTING_ENV_VARS,
    _get_bedrock_model_region,
    _guard_request_routing_globals,
    _has_live_provider_api_key_environment,
    _has_provider_api_key_global,
    _is_cloudflare_gateway,
    _is_openai_compatible_request_provider,
    _request_local_openai_headers,
    _uses_openai_responses_transport,
    _uses_provider_api_key,
    _vertex_project_from_environment,
)
from pr_agent.algo.ai_handlers.litellm.litellm_messages import MessagesMixin
from pr_agent.algo.ai_handlers.litellm.litellm_routing import _strip_openai_azure_prefixes
from pr_agent.algo.ai_handlers.litellm_helpers import _get_azure_ad_token
from pr_agent.algo.url_safety import with_safe_redirects
from pr_agent.log import get_logger

PROVIDER_SETTING_PATHS = {
    "anthropic": {"api_key": "ANTHROPIC.KEY"},
    "codestral": {"api_key": "CODESTRAL.KEY"},
    "cohere": {"api_key": "COHERE.KEY"},
    "cohere_chat": {"api_key": "COHERE.KEY"},
    "compactifai": {"api_key": "COMPACTIFAI.KEY"},
    "dashscope": {"api_key": "DASHSCOPE.KEY"},
    "databricks": {"api_key": "DATABRICKS.API_KEY", "api_base": "DATABRICKS.API_BASE"},
    "deepinfra": {"api_key": "DEEPINFRA.KEY"},
    "deepseek": {"api_key": "DEEPSEEK.KEY"},
    "gemini": {"api_key": "GOOGLE_AI_STUDIO.GEMINI_API_KEY"},
    "groq": {"api_key": "GROQ.KEY"},
    "huggingface": {"api_key": "HUGGINGFACE.KEY", "api_base": "HUGGINGFACE.API_BASE"},
    "mistral": {"api_key": "MISTRAL.KEY"},
    "moonshot": {"api_key": "MOONSHOT.KEY", "api_base": "MOONSHOT.API_BASE"},
    "ollama": {"api_key": "OLLAMA.API_KEY", "api_base": "OLLAMA.API_BASE"},
    "openrouter": {"api_key": "OPENROUTER.KEY", "api_base": "OPENROUTER.API_BASE"},
    "replicate": {"api_key": "REPLICATE.KEY"},
    "sambanova": {"api_key": "SAMBANOVA.KEY"},
    "text-completion-codestral": {"api_key": "CODESTRAL.KEY"},
    "xai": {"api_key": "XAI.KEY"},
    "xiaomi_mimo": {"api_key": "XIAOMI_MIMO.KEY"},
    "zai": {"api_key": "ZAI.KEY"},
}

AZURE_AD_TOKEN_ENV_VARS = ("AZURE_AD_TOKEN", "AZURE_OPENAI_AD_TOKEN")

OPENAI_DEFAULT_API_BASE = "https://api.openai.com/v1"

_OPENROUTER_APP_URL = "https://github.com/the-pr-agent/pr-agent"

_OPENROUTER_APP_TITLE = "PR-Agent"

_IMAGE_HEAD_TIMEOUT_SECONDS = 5

_IMAGE_NOT_ALIVE_MESSAGE = (
    "The image link is not [alive](img_path).\n"
    "Please repost the original image as a comment, and send the question again with 'quote reply' "
    "(see [instructions](https://docs.pr-agent.ai/tools/ask/#ask-on-images))."
)


def _first_environment_value(environment_variables):
    """Return the first non-empty value among the environment variables, if any."""
    for environment_variable in environment_variables:
        value = os.environ.get(environment_variable)
        if value:
            return value
    return None


class RequestMixin(MessagesMixin):
    def _snapshot_provider_request_params(self, settings) -> dict:
        """Capture provider credentials and endpoints for this handler instance."""
        provider_params = {}
        for provider, setting_paths in PROVIDER_SETTING_PATHS.items():
            params = {
                parameter: settings.get(setting_path, None)
                for parameter, setting_path in setting_paths.items()
                if settings.get(setting_path, None)
            }
            if params:
                provider_params[provider] = params

        for provider, environment_variables in PROVIDER_API_BASE_ENV_VARS.items():
            if provider_params.get(provider, {}).get("api_base"):
                continue
            api_base = _first_environment_value(environment_variables)
            if api_base:
                provider_params.setdefault(provider, {})["api_base"] = api_base

        if "api_base" not in provider_params.get("cloudflare", {}):
            cloudflare_account_id = os.environ.get("CLOUDFLARE_ACCOUNT_ID")
            if cloudflare_account_id:
                provider_params.setdefault("cloudflare", {})["api_base"] = (
                    f"https://api.cloudflare.com/client/v4/accounts/{cloudflare_account_id}/ai/v1"
                )

        for provider in ("watsonx", "watsonx_text"):
            for parameter, environment_variables in PROVIDER_ROUTING_ENV_VARS[provider].items():
                if provider_params.get(provider, {}).get(parameter):
                    continue
                value = _first_environment_value(environment_variables)
                if value:
                    provider_params.setdefault(provider, {})[parameter] = value

        aws_region = self._resolve_aws_region(settings)
        if aws_region:
            provider_params.setdefault("bedrock", {})["aws_region_name"] = aws_region
        mantle_aws_region = aws_region
        use_imds = os.environ.get("AWS_USE_IMDS", "").strip().lower() in ("1", "true", "yes")
        has_static_credentials = all(settings.get(f"aws.{name}", None) for name in (
            "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_REGION_NAME",
        ))
        if not use_imds and not has_static_credentials:
            # Native Mantle ignores AWS_DEFAULT_REGION. Pin its default too, so
            # the shared AWS credential snapshot cannot change the request region.
            mantle_aws_region = (
                os.environ.get("AWS_REGION_NAME")
                or settings.get("aws.AWS_REGION_NAME", None)
                or os.environ.get("AWS_REGION")
                or "us-east-1"
            )
        bedrock_mantle_region = os.environ.get("BEDROCK_MANTLE_REGION") or mantle_aws_region
        bedrock_mantle_api_base = provider_params.get("bedrock_mantle", {}).get("api_base")
        if bedrock_mantle_api_base and MANTLE_HOST_RE is not None:
            match = MANTLE_HOST_RE.match(bedrock_mantle_api_base.rstrip("/"))
            if match:
                bedrock_mantle_region = match.group(1)
        if bedrock_mantle_region:
            provider_params.setdefault("bedrock_mantle", {})["aws_region_name"] = bedrock_mantle_region

        for provider in JSONProviderRegistry.list_providers():
            provider_config = JSONProviderRegistry.get(provider)
            if provider_config is None or provider_params.get(provider, {}).get("api_base"):
                continue
            api_base_env = getattr(provider_config, "api_base_env", None)
            if not api_base_env:
                continue
            api_base = os.environ.get(api_base_env)
            if api_base:
                provider_params.setdefault(provider, {})["api_base"] = api_base

        openai_params = {
            parameter: value
            for parameter, value in {
                "api_key": settings.get("OPENAI.KEY", None),
                "api_base": (
                    settings.get("OPENAI.API_BASE", None)
                    or os.environ.get("OPENAI_BASE_URL")
                    or os.environ.get("OPENAI_API_BASE")
                ),
                "api_version": settings.get("OPENAI.API_VERSION", None),
                "organization": settings.get("OPENAI.ORG", None) or os.environ.get("OPENAI_ORGANIZATION"),
            }.items()
            if value
        }
        if openai_params:
            provider_params["openai"] = openai_params

        bedrock_runtime_endpoint = (
            settings.get("aws.AWS_BEDROCK_RUNTIME_ENDPOINT", None)
            or os.environ.get("AWS_BEDROCK_RUNTIME_ENDPOINT")
        )
        if bedrock_runtime_endpoint:
            for provider in ("bedrock", "bedrock_mantle"):
                provider_params.setdefault(provider, {})[
                    "aws_bedrock_runtime_endpoint"
                ] = bedrock_runtime_endpoint

        configured_api_base = settings.get("OPENAI.API_BASE", None)
        configured_api_version = settings.get("OPENAI.API_VERSION", None)
        azure_api_base = os.environ.get("AZURE_API_BASE")
        azure_api_version = os.environ.get("AZURE_API_VERSION")
        azure_ad_api_base = settings.get("AZURE_AD.API_BASE", None) if self._azure_ad else None
        if azure_ad_api_base:
            request_api_base = azure_ad_api_base
            request_api_version = configured_api_version or azure_api_version
        elif self._openai_api_base_is_azure:
            if configured_api_base:
                request_api_base = configured_api_base
                request_api_version = configured_api_version or azure_api_version
            else:
                request_api_base = azure_api_base
                request_api_version = azure_api_version or configured_api_version
        elif azure_api_base:
            request_api_base = azure_api_base
            request_api_version = azure_api_version or configured_api_version
        else:
            request_api_base = configured_api_base
            request_api_version = configured_api_version or azure_api_version

        # The SDK endpoint alias is a fallback, not an override of configured routing.
        request_api_base = request_api_base or os.environ.get("AZURE_OPENAI_ENDPOINT")

        # Cloudflare's key branch lets the SDK read this alias independently.
        self._azure_sdk_ad_token = os.environ.get("AZURE_OPENAI_AD_TOKEN")
        azure_params = {
            parameter: value
            for parameter, value in {
                "api_key": (
                    settings.get("OPENAI.KEY", None)
                    if settings.get("OPENAI.API_TYPE", None) == "azure"
                    else None
                ),
                "api_base": request_api_base,
                "api_version": request_api_version,
                "azure_ad_token": (
                    os.environ.get("AZURE_AD_TOKEN") or self._azure_sdk_ad_token
                ),
            }.items()
            if value
        }
        if azure_params:
            provider_params["azure"] = {key: value for key, value in azure_params.items() if value}

        vertex_params = {
            parameter: value
            for parameter, value in {
                "vertex_project": (
                    settings.get("VERTEXAI.VERTEX_PROJECT", None)
                    or _vertex_project_from_environment()
                ),
                "vertex_location": (
                    settings.get("VERTEXAI.VERTEX_LOCATION", None)
                    or os.environ.get("VERTEXAI_LOCATION")
                    or os.environ.get("VERTEX_LOCATION")
                ),
            }.items()
            if value
        }
        vertex_credentials = self._vertex_credentials
        if self._vertex_gac_adc is not None:
            vertex_params["vertex_credentials"] = self._vertex_gac_adc["cache_key"]
        elif vertex_credentials:
            vertex_params["vertex_credentials"] = vertex_credentials
        elif self._vertex_default_adc is not None:
            vertex_params["vertex_credentials"] = self._vertex_default_adc["cache_key"]
        if vertex_params:
            provider_params.setdefault("vertex_ai", {}).update(vertex_params)

        if settings.get("OPENROUTER.KEY", None) or any(
            os.environ.get(environment_variable)
            for environment_variable in PROVIDER_API_KEY_ENV_VARS["openrouter"]
        ):
            openrouter_api_base = (
                settings.get("OPENROUTER.API_BASE", None)
                or os.environ.get("OPENROUTER_API_BASE")
                or "https://openrouter.ai/api/v1"
            )
            provider_params.setdefault("openrouter", {}).setdefault("api_base", openrouter_api_base)
        return provider_params

    @staticmethod
    def _snapshot_provider_environment_api_keys() -> dict:
        """Capture native provider API keys without mixing them with configured credentials."""
        provider_api_keys = {}
        for provider, environment_variables in PROVIDER_API_KEY_ENV_VARS.items():
            api_key = _first_environment_value(environment_variables)
            if api_key:
                provider_api_keys[provider] = api_key
        for provider in JSONProviderRegistry.list_providers():
            provider_config = JSONProviderRegistry.get(provider)
            if provider_config is None or provider in provider_api_keys:
                continue
            api_key_env = getattr(provider_config, "api_key_env", None)
            if not api_key_env:
                continue
            api_key = os.environ.get(api_key_env)
            if api_key:
                provider_api_keys[provider] = api_key
        return provider_api_keys

    def _captured_api_key(self, provider: str):
        """Return the API key captured for a provider, preferring configured params over the environment."""
        return (
            getattr(self, "_provider_request_params", {}).get(provider, {}).get("api_key")
            or getattr(self, "_provider_environment_api_keys", {}).get(provider)
        )

    @staticmethod
    def _snapshot_request_headers(settings) -> dict:
        """Capture explicitly configured headers for every request from this handler."""
        raw_headers = settings.get("LITELLM.EXTRA_HEADERS", None)
        if not raw_headers:
            return {}
        try:
            request_headers = json.loads(raw_headers)
        except (json.JSONDecodeError, TypeError) as e:
            raise ValueError(f"LITELLM.EXTRA_HEADERS contains invalid JSON: {str(e)}") from e
        if not isinstance(request_headers, dict):
            raise ValueError("LITELLM.EXTRA_HEADERS must be a JSON object")
        return request_headers

    def _uses_captured_azure_companion_auth(self, provider):
        if provider not in ("azure", "azure_ai") or not getattr(self, "_azure_companion_auth", False):
            return False
        if provider == "azure_ai":
            # This bridge covers initially tokenless raw companion selection,
            # not another Azure key or AD-token choice in the common validator.
            snapshot = self._raw_guard_auth_snapshot
            return not (snapshot["azure_key"] or snapshot["azure_ad_token"])
        return True
    def _get_provider_request_params(
        self,
        model: str,
        azure_ad_token=None,
        provider=None,
        transport_provider=None,
        transport_model=None,
        aws_request_credentials=None,
    ) -> dict:
        """Return only the credentials and routing parameters for this model's provider."""
        provider = provider or self._resolve_request_provider(model)
        if provider in AWS_REQUEST_PROVIDERS:
            self._validate_aws_request_endpoint_environment()
        if transport_provider is None:
            transport_provider = self._resolve_request_transport_provider(model) or provider
        provider_params = getattr(self, "_provider_request_params", {})
        provider_environment_api_keys = getattr(self, "_provider_environment_api_keys", {})
        openai_api_base_is_azure = getattr(self, "_openai_api_base_is_azure", getattr(self, "azure", False))
        if provider in OPENAI_COMPATIBLE_REQUEST_PROVIDERS:
            openai_params = {} if openai_api_base_is_azure else provider_params.get("openai", {})
            params = {
                key: openai_params[key]
                for key in ("api_key", "api_base")
                if openai_params.get(key)
            }
            native_api_key = provider_environment_api_keys.get(provider)
            if provider == "openai_like" and provider_params.get(provider, {}).get("api_base"):
                params["api_base"] = provider_params[provider]["api_base"]
                if params["api_base"] != openai_params.get("api_base"):
                    params.pop("api_key", None)
            if provider == "openai_like" and native_api_key:
                params["api_key"] = native_api_key
            elif "api_key" not in params and native_api_key:
                params["api_key"] = native_api_key
            if provider == "openai_like" and "api_key" not in params and (
                openai_params.get("api_key")
                or getattr(litellm, "api_key", None)
                or getattr(litellm, "openai_key", None)
                or _has_provider_api_key_global(provider)
                or provider_environment_api_keys.get("openai")
                or _has_live_provider_api_key_environment(provider)
                or os.environ.get("OPENAI_API_KEY")
            ):
                params["api_key"] = DUMMY_LITELLM_API_KEY
            if provider == "custom_openai" and "api_key" not in params:
                params["api_key"] = DUMMY_LITELLM_API_KEY
            if provider == "custom_openai" and "api_base" not in params:
                params["api_base"] = OPENAI_DEFAULT_API_BASE
            request_headers = _request_local_openai_headers(transport_provider, model=transport_model or model)
            if request_headers is not None:
                params["headers"] = request_headers
            return self._finalize_provider_request_params(provider, params)
        if provider is None:
            # OPENAI.API_BASE also configures gateways such as MOSAICO whose model
            # names can retain another provider prefix. Forward only the matching
            # request-local key to that explicitly configured endpoint.
            openai_params = (
                {}
                if openai_api_base_is_azure
                else getattr(self, "_provider_request_params", {}).get("openai", {})
            )
            api_base = openai_params.get("api_base")
            params = {"api_base": api_base} if api_base else {}
            request_api_key = openai_params.get("api_key") or provider_environment_api_keys.get("openai")
            if api_base:
                params["api_key"] = request_api_key or DUMMY_LITELLM_API_KEY
            elif (
                getattr(litellm, "api_key", None)
                or getattr(litellm, "openai_key", None)
                or os.environ.get("OPENAI_API_KEY")
                or getattr(openai, "api_key", None)
            ):
                params["api_key"] = DUMMY_LITELLM_API_KEY
            return self._finalize_provider_request_params(provider, params)
        if provider in MANAGED_AUTH_REQUEST_PROVIDERS:
            params = dict(provider_params.get(provider, {}))
            params["api_key"] = DUMMY_LITELLM_API_KEY
            request_headers = _request_local_openai_headers(transport_provider, model=transport_model or model)
            if request_headers is not None:
                params["headers"] = request_headers
            return self._finalize_provider_request_params(provider, params)
        params = dict(provider_params.get(provider, {}))
        if provider == "gdc":
            api_base = params.get("api_base")
            if not api_base:
                raise ValueError("GDC API base was not resolved for this request; set GDC_API_BASE")
            if "/v1/projects/" not in api_base:
                from litellm.llms.gdc.chat.transformation import GDCGeminiConfig

                routing = {
                    name: provider_params.get("vertex_ai", {}).get(name)
                    for name in ("vertex_project", "vertex_location")
                }
                if not all(routing.values()):
                    raise ValueError("GDC host routing requires captured Vertex project and location")
                # Native dispatch places routing kwargs below process globals.
                # Resolve the full URL first, using the native highest-priority
                # inputs, so authentication and quota headers share this route.
                params["api_base"] = GDCGeminiConfig().get_complete_url(
                    api_base=api_base, api_key=params.get("api_key"), model=transport_model or model,
                    optional_params={}, litellm_params=routing,
                )
        if provider == "vertex_ai":
            if self._vertex_credentials_error:
                raise ValueError(
                    f"Unable to snapshot explicit Vertex credentials: {self._vertex_credentials_error}"
                )
            if self._vertex_credentials is None:
                captured_path = (self._vertex_default_adc or {}).get("explicit_path")
                live_path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
                if os.environ.get("VERTEXAI_CREDENTIALS") or (live_path and live_path != captured_path):
                    raise ValueError("Refusing live Vertex credential environment fallback")
        if provider == "openrouter" and not params and not provider_environment_api_keys.get("openrouter"):
            openai_params = {} if openai_api_base_is_azure else provider_params.get("openai", {})
            gateway_api_base = openai_params.get("api_base")
            gateway_api_key = openai_params.get("api_key") or provider_environment_api_keys.get("openai")
            if gateway_api_base and gateway_api_key:
                params.update(api_base=gateway_api_base, api_key=gateway_api_key)
        if provider == "openrouter" and "api_base" not in params and (
            params.get("api_key")
            or provider_environment_api_keys.get("openrouter")
            or _has_live_provider_api_key_environment("openrouter")
        ):
            params["api_base"] = "https://openrouter.ai/api/v1"
        volcengine_responses = provider == "volcengine" and _uses_openai_responses_transport(
            transport_model or model, transport_provider,
        )
        if volcengine_responses:
            # Native provider resolution prefers VOLCENGINE_API_KEY; only the
            # Responses transport falls back to ARK_API_KEY afterward.
            if "api_key" not in params:
                api_key = provider_environment_api_keys.get(provider) or getattr(self, "_volcengine_ark_api_key", None)
                if api_key:
                    params["api_key"] = api_key
        if (
            _is_openai_compatible_request_provider(provider)
            and not params
            and not provider_environment_api_keys.get(provider)
        ):
            # Use OPENAI.API_BASE only when this provider has no native request
            # identity. This prevents sending provider credentials to a gateway.
            api_base = None if openai_api_base_is_azure else provider_params.get("openai", {}).get("api_base")
            if api_base:
                params["api_base"] = api_base
                params["api_key"] = (
                    provider_params.get("openai", {}).get("api_key")
                    or provider_environment_api_keys.get("openai")
                    or DUMMY_LITELLM_API_KEY
                )
        if volcengine_responses and "api_key" not in params and os.environ.get("ARK_API_KEY"):
            raise ValueError("Refusing Volcengine ARK API key added after handler initialization")
        if provider in ("watsonx", "watsonx_text") and "api_key" not in params and (
            params.get("token") or params.get("zen_api_key")
        ):
            # LiteLLM resolves a Watsonx API key before applying explicit token
            # or Zen authentication. Block that ambient fallback request-locally.
            params["api_key"] = DUMMY_LITELLM_API_KEY
        if "api_key" not in params:
            api_key = provider_environment_api_keys.get(provider)
            if api_key:
                params["api_key"] = api_key
        if provider == "snowflake":
            # Require captured identity before the generic placeholder guard;
            # native Snowflake cannot authenticate a keyless request.
            if not params.get("api_key"):
                raise ValueError("Snowflake JWT was not resolved for this request; set SNOWFLAKE_JWT")
            if not params.get("api_base"):
                account_id = getattr(self, "_snowflake_account_id", "")
                if not account_id:
                    raise ValueError("Snowflake account was not resolved for this request; set SNOWFLAKE_ACCOUNT_ID")
                params["account_id"] = account_id
        if provider in ("hosted_vllm", "lm_studio") and params.get("api_base") and "api_key" not in params:
            params["api_key"] = DUMMY_LITELLM_API_KEY
        # Unlike Mantle, classic Bedrock never consumes litellm.api_key.
        if provider == "bedrock" and "api_key" not in params and _has_live_provider_api_key_environment(provider):
            raise ValueError("Refusing process-wide Bedrock bearer token fallback")
        if provider in ("sagemaker_chat", "sagemaker_nova") and os.environ.get("AWS_BEARER_TOKEN_BEDROCK"):
            # LiteLLM's SageMaker signer ignores api_key and can use
            # AWS_BEARER_TOKEN_BEDROCK from the environment instead of SigV4.
            raise ValueError("Refusing Bedrock bearer token fallback for SageMaker")
        if provider == "azure" and getattr(self, "_azure_ad", False):
            if azure_ad_token is None:
                raise ValueError("Azure AD token was not resolved for this request")
            params.pop("api_key", None)
            params["azure_ad_token"] = azure_ad_token
        if provider == "azure" and "azure_ad_token" not in params and any(
            os.environ.get(environment_variable) for environment_variable in AZURE_AD_TOKEN_ENV_VARS
        ):
            raise ValueError("Refusing Azure AD token added after handler initialization")
        if provider == "anthropic" and "api_key" not in params:
            # LiteLLM has no completion parameter for ANTHROPIC_AUTH_TOKEN. The
            # placeholder blocks ambient API keys until the request-local bridge
            # restores Anthropic's keyless state and supplies the bearer token.
            params["api_key"] = DUMMY_LITELLM_API_KEY
        requires_api_key_guard = provider == "bedrock_mantle" or (
            provider not in AWS_REQUEST_PROVIDERS
            and provider != "vertex_ai"
            and (_uses_provider_api_key(provider) or provider in getattr(litellm, "provider_list", ()))
        )
        companion_auth = (
            self._uses_captured_azure_companion_auth(provider)
            and not _is_cloudflare_gateway(params.get("api_base"))
        )
        # Token- or companion-based Azure requests must block even a key that appears only
        # after native dispatch starts, not just an already visible fallback.
        if "api_key" not in params and requires_api_key_guard and (
            (provider == "azure" and params.get("azure_ad_token"))
            or companion_auth
            or getattr(litellm, "api_key", None)
            or _has_provider_api_key_global(provider)
            or (
                _is_openai_compatible_request_provider(provider)
                and (getattr(litellm, "openai_key", None) or provider_environment_api_keys.get("openai"))
            )
            or _has_live_provider_api_key_environment(provider)
        ):
            params["api_key"] = DUMMY_LITELLM_API_KEY
            params["_raw_api_key_guard"] = True
            if provider == "azure" and str(params.get("azure_ad_token") or "").startswith("oidc/"):
                params["_azure_oidc_guard"] = True
            elif provider == "azure" and (params.get("azure_ad_token") or companion_auth):
                params["_azure_ad_guard"] = True
        if provider == "openai" and "api_key" not in params:
            # Do not trust process-wide LiteLLM globals here: another request or
            # embedding may have populated them with a different tenant's key.
            params["api_key"] = DUMMY_LITELLM_API_KEY
        if provider == "openai" and "api_base" not in params:
            params["api_base"] = OPENAI_DEFAULT_API_BASE
        if provider == "gemini":
            # Freeze absence before LiteLLM moves dispatch to an executor, where
            # a later key/base would otherwise replace the native default route.
            params.setdefault("api_key", DUMMY_LITELLM_API_KEY)
            if "api_base" not in params:
                from litellm.llms.vertex_ai.common_utils import _get_gemini_url

                native_model = (transport_model or model).removeprefix("gemini/")
                url, endpoint = _get_gemini_url(mode="chat", model=native_model, stream=False)
                suffix = f"/models/{native_model}:{endpoint}"
                if not url.endswith(suffix) or len(url) == len(suffix):
                    raise RuntimeError("LiteLLM's Gemini default URL is incompatible with request isolation")
                params["api_base"] = url[:-len(suffix)]
        if provider in AWS_REQUEST_PROVIDERS:
            model_region = (
                _get_bedrock_model_region(transport_model or model, self._bedrock_model_id_for(model))
                if provider == "bedrock" else None
            )
            if model_region:
                # Native model regions precede environment/settings regions;
                # capturing credentials must not promote their region above it.
                params["aws_region_name"] = model_region
            uses_bedrock_bearer = (
                provider in ("bedrock", "bedrock_mantle")
                and params.get("api_key") not in (None, DUMMY_LITELLM_API_KEY)
            )
            if not uses_bedrock_bearer:
                if any(os.environ.get(variable) for variable in LITELLM_AWS_CREDENTIAL_SELECTOR_ENV_VARS):
                    # LiteLLM resolves these selectors ahead of explicit
                    # request credentials, which would replace the isolated keys.
                    raise ValueError(f"Refusing ambient LiteLLM AWS credential selector for provider {provider}")
                aws_request_credentials = dict(aws_request_credentials or {})
                if (provider == "bedrock_mantle" or model_region) and params.get("aws_region_name"):
                    aws_request_credentials["aws_region_name"] = params["aws_region_name"]
                if not (
                    aws_request_credentials.get("aws_access_key_id")
                    and aws_request_credentials.get("aws_secret_access_key")
                ):
                    if getattr(self, "_aws_environment_credentials_incomplete", False):
                        raise ValueError("AWS environment credentials are incomplete")
                    raise ValueError("AWS credentials were not resolved for this request")
                if not aws_request_credentials.get("aws_region_name"):
                    raise ValueError(
                        "AWS region was not resolved for this request; set AWS_REGION_NAME, "
                        "aws.AWS_REGION_NAME, AWS_REGION, or AWS_DEFAULT_REGION"
                    )
                params.update(aws_request_credentials)
        request_headers = _request_local_openai_headers(
            transport_provider,
            params.get("organization"),
            transport_model or model,
        )
        if request_headers is not None:
            params["headers"] = request_headers
        return self._finalize_provider_request_params(provider, params)

    @staticmethod
    def _with_openrouter_attribution(headers: dict) -> dict:
        """Attribute OpenRouter requests without overriding explicit headers."""
        normalized = {name.lower(): value for name, value in headers.items()}
        if "http-referer" in normalized:
            site_url = normalized["http-referer"]
        else:
            site_url = litellm.get_secret("OR_SITE_URL") or _OPENROUTER_APP_URL

        if "x-openrouter-title" in normalized:
            title = normalized["x-openrouter-title"]
        elif "x-title" in normalized:
            title = normalized["x-title"]
        else:
            title = litellm.get_secret("OR_APP_NAME") or _OPENROUTER_APP_TITLE

        other_headers = {
            name: value for name, value in headers.items()
            if name.lower() not in ("http-referer", "x-openrouter-title", "x-title")
        }
        return {
            **other_headers,
            "HTTP-Referer": site_url,
            "X-OpenRouter-Title": title,
            "X-Title": title,  # Keep LiteLLM's legacy title consistent.
        }

    def _finalize_provider_request_params(self, provider: str | None, params: dict) -> dict:
        """Merge request-local headers and reject LiteLLM's process-wide header fallback."""
        params = _guard_request_routing_globals(provider, params)
        watsonx_token = params.pop("token", None) if provider in ("watsonx", "watsonx_text") else None
        request_headers = dict(getattr(self, "_request_headers", {}))
        for header, value in (params.get("headers") or {}).items():
            matching_headers = [name for name in request_headers if name.lower() == header.lower()]
            if matching_headers and isinstance(value, openai.Omit):
                value = request_headers[matching_headers[-1]]
            for matching_header in matching_headers:
                del request_headers[matching_header]
            request_headers[header] = value
        authorization_headers = [header for header in request_headers if header.lower() == "authorization"]
        has_authorization = bool(authorization_headers)
        if provider in ("watsonx", "watsonx_text") and has_authorization:
            authorization = request_headers[authorization_headers[-1]]
            for header in authorization_headers:
                del request_headers[header]
            request_headers["Authorization"] = authorization
        if watsonx_token and not has_authorization:
            request_headers["Authorization"] = f"Bearer {watsonx_token}"
            has_authorization = True
        if provider in ("watsonx", "watsonx_text") and has_authorization:
            params.pop("zen_api_key", None)
            params["api_key"] = DUMMY_LITELLM_API_KEY
        if request_headers:
            params["headers"] = request_headers
        elif getattr(litellm, "headers", None):
            raise ValueError(f"Refusing process-wide LiteLLM headers fallback for provider {provider or 'unknown'}")
        if provider == "openrouter":
            params["headers"] = self._with_openrouter_attribution(request_headers)
        return params

    def _requires_streaming(self, model: str) -> bool:
        """Return whether this model requires streaming after OpenAI/Azure routing."""
        normalized_model = _strip_openai_azure_prefixes(model)
        return any(
            _strip_openai_azure_prefixes(candidate) == normalized_model
            for candidate in self.streaming_required_models
        )

    def _force_streaming_for_request(self, custom_llm_provider, api_base) -> bool:
        """Return whether an OpenAI-compatible endpoint requires streaming."""
        custom_llm_provider = str(custom_llm_provider or "").strip().lower()
        api_base = api_base.strip().lower() if isinstance(api_base, str) else ""
        return (
            bool(custom_llm_provider)
            and custom_llm_provider == self.force_streaming_provider
            and bool(self.force_streaming_api_base_substrings)
            and any(substring in api_base for substring in self.force_streaming_api_base_substrings)
        )

    async def _get_provider_request_params_async(
        self,
        model: str,
        provider=None,
        transport_provider=None,
        transport_model=None,
        aws_request_credentials=None,
    ) -> dict:
        """Resolve provider parameters without blocking the event loop on Azure AD refresh."""
        provider = provider or self._resolve_request_provider(model)
        azure_ad_token = None
        if getattr(self, "_azure_ad", False) and provider == "azure":
            azure_ad_token = await asyncio.to_thread(_get_azure_ad_token, self._azure_ad_credential)
        return self._get_provider_request_params(
            model,
            azure_ad_token=azure_ad_token,
            provider=provider,
            transport_provider=transport_provider,
            transport_model=transport_model,
            aws_request_credentials=aws_request_credentials,
        )
    @staticmethod
    async def _image_url_error(img_path: str) -> str | None:
        """Return an error message when the image URL is unsafe or unreachable, else None.

        The probe is https-only and follows at most MAX_SAFE_REDIRECTS redirects, validating
        every hop against the SSRF guard, so a comment cannot aim PR-Agent at an internal
        address or a long redirect chain.
        """

        async def _status(response, _url):
            return response.status

        try:
            timeout = aiohttp.ClientTimeout(total=_IMAGE_HEAD_TIMEOUT_SECONDS)
            async with (
                asyncio.timeout(_IMAGE_HEAD_TIMEOUT_SECONDS),
                aiohttp.ClientSession(timeout=timeout, trust_env=True) as session,
            ):
                status = await with_safe_redirects(session, img_path, _status, method="HEAD")
        except Exception as e:
            get_logger().error(f"Error fetching image: {img_path}", e)
            return f"Error fetching image: {img_path}"
        if status is None:
            get_logger().error(f"Blocked unsafe or over-redirecting image URL: {img_path}")
            return _IMAGE_NOT_ALIVE_MESSAGE
        if status == 404:
            return _IMAGE_NOT_ALIVE_MESSAGE
        return None

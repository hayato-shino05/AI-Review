import asyncio
import configparser
import contextlib  # noqa: F401  (module attribute kept on this namespace after the mixin split)
import copy
import hashlib
import json
import os
import re
import shutil  # noqa: F401  (module attribute asserted by tests)
import stat  # noqa: F401  (module attribute kept on this namespace after the mixin split)
import threading

import aiohttp  # noqa: F401  (module attribute kept on this namespace after the mixin split)

import httpx  # noqa: F401  (module attribute kept on this namespace after the mixin split)
import litellm
import openai  # noqa: F401  (module attribute kept on this namespace after the mixin split)
from litellm import acompletion  # noqa: F401  (module attribute kept on this namespace after the mixin split)
from tenacity import retry, retry_if_exception, stop_after_attempt  # noqa: F401  (module attributes kept on this namespace after the mixin split)

try:
    from litellm.llms.anthropic.common_utils import AnthropicModelInfo
except ImportError:
    AnthropicModelInfo = None

try:
    from litellm.llms.openai_like.json_loader import JSONProviderRegistry
except ImportError:
    JSONProviderRegistry = None

try:
    from litellm.utils import _get_model_info_helper
except ImportError:
    _get_model_info_helper = None

try:
    from litellm.llms.bedrock_mantle.common_utils import MANTLE_HOST_RE, BedrockMantleAuthMixin
except ImportError:
    BedrockMantleAuthMixin = None
    MANTLE_HOST_RE = None

from pr_agent.algo import (
    CLAUDE_EXTENDED_THINKING_MODELS,
    GPT6_MODELS,  # noqa: F401  (module attribute re-exported for callers of this module)
    GPT6_MODELS_WITHOUT_NONE_EFFORT,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
    GPT6_OPENROUTER_ROUTING_SUFFIXES,  # noqa: F401  (module attribute re-exported for callers of this module)
    GPT6_SOL_TIER_MODELS,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
    GROK_REASONING_EFFORT_LEVELS,  # noqa: F401  (module attribute re-exported for callers of this module)
    STREAMING_REQUIRED_MODELS,
    USER_MESSAGE_ONLY_MODELS,
    normalize_litellm_model,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
)
from pr_agent.algo.ai_handlers.base_ai_handler import BaseAiHandler
from pr_agent.algo.ai_handlers.cloud_auth import (
    _BEDROCK_MANTLE_ORIGINAL_SIGNER,  # noqa: F401  (module attribute asserted by tests)
    _BEDROCK_MANTLE_ORIGINAL_TOKEN_RESOLVER,  # noqa: F401  (module attribute asserted by tests)
    _SDK_HEADER_MARKER,  # noqa: F401  (module attribute asserted by tests)
    AWS_CREDENTIAL_CHAIN_ENV_VARS,  # noqa: F401  (module attribute re-exported for callers of this module)
    AWS_REQUEST_CREDENTIAL_KEYS,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
    AWS_REQUEST_ENDPOINT_ENV_VARS,  # noqa: F401  (module attribute re-exported for callers of this module)
    AWS_REQUEST_PROVIDERS,  # noqa: F401  (module attribute re-exported for callers of this module)
    AZURE_OIDC_ENV_VARS,
    BEDROCK_MANTLE_REQUEST_BODY_EXCLUDED_KEYS,  # noqa: F401  (module attribute asserted by tests)
    BEDROCK_MANTLE_REQUEST_CONTEXT_KEYS,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
    DUMMY_LITELLM_API_KEY,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
    LITELLM_AWS_CREDENTIAL_SELECTOR_ENV_VARS,  # noqa: F401  (module attribute re-exported for callers of this module)
    LITELLM_GLOBAL_FIRST_API_BASE_PROVIDERS,  # noqa: F401  (module attribute asserted by tests)
    MANAGED_AUTH_REQUEST_PROVIDERS,  # noqa: F401  (module attribute re-exported for callers of this module)
    OPENAI_COMPATIBLE_REQUEST_PROVIDERS,  # noqa: F401  (module attribute re-exported for callers of this module)
    OPENAI_RAW_HTTP_REQUEST_PROVIDERS,  # noqa: F401  (module attribute asserted by tests)
    PROVIDER_API_BASE_ENV_VARS,  # noqa: F401  (module attribute re-exported for callers of this module)
    PROVIDER_API_KEY_ENV_VARS,  # noqa: F401  (module attribute re-exported for callers of this module)
    PROVIDER_API_KEY_GLOBALS,  # noqa: F401  (module attribute asserted by tests)
    PROVIDER_ROUTING_ENV_VARS,  # noqa: F401  (module attribute re-exported for callers of this module)
    PROVIDER_SETTING_ALIASES,  # noqa: F401  (module attribute re-exported for callers of this module)
    _anthropic_get_api_key,  # noqa: F401  (module attribute asserted by tests)
    _anthropic_get_auth_token,  # noqa: F401  (module attribute asserted by tests)
    _anthropic_request_auth_token,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
    _azure_ad_responses_request,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
    _azure_ai_native_transport,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
    _azure_oidc_entra_provider,  # noqa: F401  (module attribute asserted by tests)
    _azure_oidc_request,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
    _bedrock_mantle_block_bearer,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
    _bedrock_mantle_request_credentials,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
    _bedrock_mantle_resolve_bearer_token,  # noqa: F401  (module attribute asserted by tests)
    _bedrock_mantle_sign_request,  # noqa: F401  (module attribute asserted by tests)
    _CapturedSDKHeader,  # noqa: F401  (module attribute asserted by tests)
    _check_sdk_marker_collision,
    _databricks_request_keyless,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
    _exchange_azure_oidc_token,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
    _get_bedrock_model_region,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
    _google_cloud_sdk,
    _guard_request_routing_globals,  # noqa: F401  (module attribute re-exported for callers of this module)
    _has_live_provider_api_key_environment,  # noqa: F401  (module attribute re-exported for callers of this module)
    _has_provider_api_key_global,  # noqa: F401  (module attribute re-exported for callers of this module)
    _install_anthropic_auth_token_bridge,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
    _install_azure_oidc_bridge,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
    _install_bedrock_mantle_signer_bridge,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
    _install_databricks_keyless_bridge,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
    _install_raw_api_key_guard_bridge,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
    _install_raw_api_key_guard_override_bridge,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
    _install_sdk_header_bridge,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
    _install_vertex_default_adc_bridge,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
    _install_vertex_executable_guard,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
    _install_vertex_impersonated_credentials_bridge,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
    _install_vertex_wif_project_bridge,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
    _is_cloudflare_gateway,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
    _is_openai_compatible_request_provider,  # noqa: F401  (module attribute re-exported for callers of this module)
    _load_vertex_default_adc,  # noqa: F401  (module attribute asserted by tests)
    _merge_sdk_headers,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
    _raw_api_key_guard_auth,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
    _raw_api_key_guard_provider,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
    _raw_guard_has_header_only_auth,  # noqa: F401  (module attribute asserted by tests)
    _request_local_openai_headers,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
    _require_litellm_interface,
    _resolve_bedrock_mantle_bearer_token,  # noqa: F401  (module attribute asserted by tests)
    _sdk_request_headers,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
    _SDKHeaderLoggingProxy,  # noqa: F401  (module attribute asserted by tests)
    _SDKHeaderSnapshot,  # noqa: F401  (module attribute asserted by tests)
    _sign_bedrock_mantle_request,  # noqa: F401  (module attribute asserted by tests)
    _snapshot_cloud_sdk_project,
    _uses_openai_responses_transport,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
    _uses_openai_text_completion_transport,  # noqa: F401  (module attribute asserted by tests)
    _uses_provider_api_key,  # noqa: F401  (module attribute re-exported for callers of this module)
    _vertex_aws_credentials_from_snapshot,  # noqa: F401  (module attribute asserted by tests)
    _vertex_project_from_environment,  # noqa: F401  (module attribute re-exported for callers of this module)
    _vertex_request_active,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
    _vertex_request_aws_environment,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
    _vertex_request_credentials,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
    _vertex_request_default_adc,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
)
from pr_agent.algo.ai_handlers.litellm import (  # noqa: F401  (module attributes re-exported by this module)
    AWSMixin,
    CompletionMixin,
    MessagesMixin,
    PipelineMixin,
    RequestMixin,
    RoutingMixin,
)
from pr_agent.algo.ai_handlers.litellm.litellm_aws import AWS_PROVIDER_CALL_FALLBACK_MESSAGE  # noqa: F401  (module attribute kept on this namespace after the mixin split)
from pr_agent.algo.ai_handlers.litellm.litellm_messages import (  # noqa: F401  (module attributes re-exported by this module)
    MIN_MAX_OUTPUT_TOKENS,
    _ANTHROPIC_CACHE_REQUEST_PROVIDERS,
    _ANTHROPIC_CACHE_WARNING_LOG,
    _CACHE_MESSAGE_FRAMING_ALLOWANCE,
    _CACHE_REPLY_FRAMING_ALLOWANCE,
    _as_bool,
    _as_list,
    _log_anthropic_cache_warning,
)
from pr_agent.algo.ai_handlers.litellm.litellm_pipeline import (  # noqa: F401  (module attributes re-exported by this module)
    MODEL_RETRIES,
    _coerce_string_list_config,
    _configured_client_retries,
    _should_retry_same_model,
)
from pr_agent.algo.ai_handlers.litellm.litellm_request import (  # noqa: F401  (module attributes re-exported by this module)
    AZURE_AD_TOKEN_ENV_VARS,
    OPENAI_DEFAULT_API_BASE,
    PROVIDER_SETTING_PATHS,
    _IMAGE_HEAD_TIMEOUT_SECONDS,
    _IMAGE_NOT_ALIVE_MESSAGE,
    _OPENROUTER_APP_TITLE,
    _OPENROUTER_APP_URL,
    _first_environment_value,
)
from pr_agent.algo.ai_handlers.litellm.litellm_routing import _strip_openai_azure_prefixes  # noqa: F401  (module attribute kept on this namespace after the mixin split)
from pr_agent.algo.ai_handlers.litellm_helpers import (
    EmptyTruncatedResponseError,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
    _close_stream,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
    _get_azure_ad_credential,
    _get_azure_ad_token,  # noqa: F401  (module attribute re-exported for callers of this module)
    _handle_streaming_response,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
    _process_litellm_extra_body,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
    _response_field,  # noqa: F401  (module attribute kept on this namespace after the mixin split)
    get_repetition_penalty,
)
from pr_agent.algo.prompt_fragments import render_skills_prefix  # noqa: F401  (module attribute re-exported for callers of this module)
from pr_agent.algo.run_details import _as_decimal_cost, record_ai_call  # noqa: F401  (module attribute kept on this namespace after the mixin split)
from pr_agent.algo.run_output import get_version  # noqa: F401  (module attribute kept on this namespace after the mixin split)
from pr_agent.algo.setting_utils import normalize_setting_list
from pr_agent.algo.skills_loader import get_skills_context  # noqa: F401  (module attribute re-exported for callers of this module)
from pr_agent.algo.url_safety import with_safe_redirects  # noqa: F401  (module attribute re-exported for callers of this module)
from pr_agent.algo.utils import ReasoningEffort  # noqa: F401  (module attribute kept on this namespace after the mixin split)
from pr_agent.config_loader import get_settings, get_verbosity_level, global_settings  # noqa: F401  (module attribute kept on this namespace after the mixin split)
from pr_agent.log import get_logger

AZURE_OIDC_AUTH_ENV_VARS = ("AZURE_CLIENT_SECRET", "AZURE_USERNAME", "AZURE_PASSWORD")


class LiteLLMAIHandler(
    RoutingMixin, AWSMixin, RequestMixin, MessagesMixin, PipelineMixin, CompletionMixin, BaseAiHandler,
):
    """Handle chat completions across supported providers through LiteLLM.

    Request isolation covers PR-Agent settings and captured provider environment values,
    not deployment-owned LiteLLM secret managers. Embedding applications must keep
    process environment and LiteLLM globals stable while requests run; this handler
    is not a sandbox for external code mutating shared authentication or routing state.
    """

    def __init__(self):
        """Initialize provider credentials and request settings from configuration."""
        _require_litellm_interface(
            JSONProviderRegistry, "JSONProviderRegistry", ("list_providers", "get", "exists", "supports_responses_api"),
        )
        settings = get_settings()
        self._azure_ad = bool(settings.get("AZURE_AD.CLIENT_ID", None))
        self._azure_oidc_environment = {name: os.environ.get(name) for name in AZURE_OIDC_ENV_VARS}
        self._azure_oidc_auth_environment = {name: os.environ.get(name) for name in AZURE_OIDC_AUTH_ENV_VARS}
        self._azure_companion_auth = bool(
            self._azure_oidc_environment["AZURE_CLIENT_ID"] and (
                (self._azure_oidc_environment["AZURE_TENANT_ID"]
                 and self._azure_oidc_auth_environment["AZURE_CLIENT_SECRET"])
                or (self._azure_oidc_auth_environment["AZURE_USERNAME"]
                    and self._azure_oidc_auth_environment["AZURE_PASSWORD"])
            )
        )
        self._raw_guard_auth_snapshot = {
            "generic_key": bool(getattr(litellm, "api_key", None)),
            "xai_key": bool(getattr(litellm, "xai_key", None)),
            "azure_key": bool(
                getattr(litellm, "azure_key", None) or os.environ.get("AZURE_OPENAI_API_KEY")
                or os.environ.get("AZURE_API_KEY") or self._azure_ad
                or (settings.get("OPENAI.API_TYPE", None) == "azure" and settings.get("OPENAI.KEY", None))
            ),
            "azure_ad_token": bool(os.environ.get("AZURE_AD_TOKEN")),
            "azure_refresh": getattr(litellm, "enable_azure_ad_token_refresh", False) is True,
            "azure_environment": {**self._azure_oidc_environment, **self._azure_oidc_auth_environment},
        }
        try:
            self._azure_ad_credential = _get_azure_ad_credential(settings) if self._azure_ad else None
        except Exception as e:
            get_logger().error(f"Failed to create Azure AD credential: {type(e).__name__}")
            raise
        self.azure = settings.get("OPENAI.API_TYPE", None) == "azure" or self._azure_ad
        self._openai_api_base_is_azure = settings.get("OPENAI.API_TYPE", None) == "azure" or (
            self._azure_ad and not settings.get("AZURE_AD.API_BASE", None)
        )
        self.repetition_penalty = None
        self._aws_use_imds = False
        self._aws_imds_mode = False
        self._aws_static_creds = None
        self._aws_environment_creds = None
        self._aws_active_creds = {}
        self._aws_environment_credentials_incomplete = False
        self._aws_imds_fell_back = False
        self._aws_boto3_creds = None  # original boto3 credentials object for IMDS refresh
        self._aws_region_name = None
        self._aws_credential_chain_environment = {}
        self._aws_credential_chain_files = {}
        self._aws_bedrock_lock = asyncio.Lock()
        self._aws_refresh_lock = threading.Lock()
        self._vertex_credentials, self._vertex_credentials_error = self._snapshot_vertex_credentials()
        self._vertex_aws_environment = {
            variable: os.environ.get(variable)
            for variable in (
                "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_REGION", "AWS_DEFAULT_REGION",
            )
        }
        self._vertex_default_adc = None
        self._vertex_gac_adc = None
        if (
            self._vertex_credentials is not None
            and not os.environ.get("VERTEXAI_CREDENTIALS")
            and os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
        ):
            # Non-SDK GAC uses Google's ADC factories, not LiteLLM's explicit
            # Vertex JSON factories. Reuse the captured loader without SDK
            # project discovery or later file/environment fallback.
            snapshot = {
                "source": "gac", "info": None, "error": None,
                "sdk_project": None, "sdk_project_error": None,
                "quota_project": os.environ.get("GOOGLE_CLOUD_QUOTA_PROJECT"),
                "gae_runtime": None, "aws_environment": dict(self._vertex_aws_environment),
            }
            try:
                snapshot["info"] = json.loads(self._vertex_credentials)
                if not isinstance(snapshot["info"], dict):
                    raise ValueError("Invalid captured Vertex ADC")
            except (TypeError, ValueError) as error:
                snapshot["error"] = type(error).__name__
            identity = hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode("utf-8")).hexdigest()
            snapshot["cache_key"] = json.dumps({"_pr_agent_default_adc": identity})
            self._vertex_gac_adc = snapshot
        cloud_sdk = None
        if self._vertex_credentials is None and self._vertex_credentials_error is None:
            cloud_sdk = _google_cloud_sdk()
        if cloud_sdk is not None:
            snapshot = {
                "info": None, "error": None, "sdk_project": None, "sdk_project_error": None,
                "explicit_path": None,
                "quota_project": os.environ.get("GOOGLE_CLOUD_QUOTA_PROJECT"),
                "gae_runtime": os.environ.get("APPENGINE_RUNTIME"),
                "aws_environment": dict(self._vertex_aws_environment),
            }
            try:
                path = cloud_sdk.get_application_default_credentials_path()
                if os.environ.get("GOOGLE_APPLICATION_CREDENTIALS") == path:
                    snapshot["explicit_path"] = path
                try:
                    with open(path, encoding="utf-8") as adc_file:
                        snapshot["info"] = json.load(adc_file)
                except FileNotFoundError:
                    pass
                else:
                    if not isinstance(snapshot["info"], dict):
                        raise ValueError("Invalid default Vertex credentials")
                    try:
                        snapshot["sdk_project"] = _snapshot_cloud_sdk_project(os.path.dirname(path))
                    except (OSError, ValueError, configparser.Error) as error:
                        snapshot["sdk_project_error"] = type(error).__name__
            except (OSError, ValueError, configparser.Error) as error:
                snapshot["error"] = type(error).__name__
            identity = hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode("utf-8")).hexdigest()
            snapshot["cache_key"] = json.dumps({"_pr_agent_default_adc": identity})
            self._vertex_default_adc = snapshot
        if self._vertex_credentials:
            try:
                vertex_info = json.loads(self._vertex_credentials)
            except (ValueError, TypeError):
                vertex_info = None
            if isinstance(vertex_info, dict) and vertex_info.get("type") == "external_account":
                source = vertex_info.get("credential_source", {})
                environment_id = source.get("environment_id", "") if isinstance(source, dict) else ""
                if isinstance(environment_id, str) and "aws" in environment_id:
                    # Separate different AWS identities without growing LiteLLM's
                    # cache for every new handler with the same captured source.
                    vertex_info["_pr_agent_aws_identity"] = hashlib.sha256(
                        json.dumps(self._vertex_aws_environment, sort_keys=True).encode("utf-8"),
                    ).hexdigest()
                    self._vertex_credentials = json.dumps(vertex_info)
        self._provider_request_params = self._snapshot_provider_request_params(settings)
        self._snowflake_account_id = os.environ.get("SNOWFLAKE_ACCOUNT_ID", "")
        self._provider_environment_api_keys = self._snapshot_provider_environment_api_keys()
        self._volcengine_ark_api_key = os.environ.get("ARK_API_KEY")
        self._request_headers = self._snapshot_request_headers(settings)
        sdk_headers = {}
        for line in os.environ.get("OPENAI_CUSTOM_HEADERS", "").split("\n"):
            if ":" not in line:
                continue
            name, value = line.split(":", 1)
            sdk_headers[name.strip()] = value.strip()
        _check_sdk_marker_collision(sdk_headers)
        _check_sdk_marker_collision(self._request_headers)
        self._sdk_header_defaults = {
            "organization": os.environ.get("OPENAI_ORG_ID"),
            "project": os.environ.get("OPENAI_PROJECT_ID"),
            "custom_headers": sdk_headers,
        }
        openrouter_settings = settings.get("openrouter", {}) or {}
        # Credentials and endpoints are isolated in _provider_request_params; keep this snapshot control-only.
        self._openrouter_controls = {
            key: copy.deepcopy(openrouter_settings.get(key))
            for key in (
                "provider_only",
                "provider_order",
                "allow_fallbacks",
                "reasoning_effort",
                "reasoning_max_tokens",
                "max_tokens",
            )
        }
        self._default_reasoning_effort = getattr(settings.config, "reasoning_effort", None)
        self._claude_thinking_controls = {
            key: copy.deepcopy(settings.config.get(key, default))
            for key, default in (
                ("enable_claude_adaptive_thinking", False),
                ("enable_claude_extended_thinking", False),
                ("extended_thinking_budget_tokens", 2048),
                ("extended_thinking_max_output_tokens", 4096),
            )
        }
        self._bedrock_model_id = settings.get("litellm.model_id", None)
        self._configured_model = getattr(settings.config, "model", None)
        self._bedrock_model_ids = dict(settings.get("litellm.model_ids", None) or {})
        self._custom_llm_provider = str(
            getattr(settings.litellm, "custom_llm_provider", "") or ""
        ).strip().lower()
        self._anthropic_auth_token = os.environ.get("ANTHROPIC_AUTH_TOKEN")
        self._request_provider_cache = {}
        self._drop_params = settings.get("LITELLM.DROP_PARAMS", None)

        if global_settings.get("LITELLM.DISABLE_AIOHTTP", False):
            litellm.disable_aiohttp_transport = True
        self._initialize_aws_request_credentials(settings)
        # LiteLLM callbacks are process globals, so only deployment settings may set them.
        if global_settings.get("LITELLM.SUCCESS_CALLBACK", None):
            litellm.success_callback = normalize_setting_list(global_settings.litellm.success_callback)
        if global_settings.get("LITELLM.FAILURE_CALLBACK", None):
            litellm.failure_callback = normalize_setting_list(global_settings.litellm.failure_callback)
        if global_settings.get("LITELLM.SERVICE_CALLBACK", None):
            litellm.service_callback = normalize_setting_list(global_settings.litellm.service_callback)
        # litellm callbacks attach full prompt and response content unless message logging is disabled.
        if settings.get("LITELLM.TURN_OFF_MESSAGE_LOGGING", False):
            litellm.turn_off_message_logging = True
        # Keep LiteLLM request spans separate from pr-agent command spans when both OTEL layers are enabled.
        if self._litellm_otel_callback_enabled() and settings.get("OTEL.IS_ENABLED", False):
            os.environ.setdefault("USE_OTEL_LITELLM_REQUEST_SPAN", "true")
        repetition_penalty = get_repetition_penalty()
        if repetition_penalty is not None:
            self.repetition_penalty = repetition_penalty

        # Models that only use user message
        self.user_message_only_models = USER_MESSAGE_ONLY_MODELS

        # Models that must never receive the temperature argument. Support is
        # otherwise derived from litellm's parameter metadata (see
        # _litellm_supports_temperature); this list overrides it for endpoints
        # whose providers reject temperature despite the metadata, and for the
        # deprecated-but-accepted case where the parameter still reaches a model.
        # Matched exactly or through any provider prefix, mirroring
        # additional_reasoning_effort_models.
        no_temperature_models = _coerce_string_list_config(
            get_settings().config.get("no_temperature_models", [])
        )
        if no_temperature_models is None:
            get_logger().warning(
                "Invalid no_temperature_models in config; expected a list of model names. "
                "Ignoring it."
            )
            no_temperature_models = []
        elif no_temperature_models and not all(
            isinstance(model, str) and model.strip() for model in no_temperature_models
        ):
            get_logger().warning(
                "Invalid no_temperature_models in config; "
                "expected a list of model name strings. "
                "Ignoring it."
            )
            no_temperature_models = []
        # Store stripped names so exact-match checks against the model succeed even when the
        # config entries contain surrounding whitespace (validation above already used strip()).
        self.no_temperature_models = [
            model.strip() for model in no_temperature_models
        ]

        # Config-listed models opt endpoints litellm does not know into receiving
        # reasoning_effort. Reasoning support otherwise comes from litellm's own
        # bundled model metadata (see _litellm_supports_reasoning).
        additional_reasoning_models = _coerce_string_list_config(
            get_settings().config.get("additional_reasoning_effort_models", [])
        )
        if additional_reasoning_models is None:
            get_logger().warning(
                "Invalid additional_reasoning_effort_models in config; expected a list of model names. "
                "Ignoring it."
            )
            additional_reasoning_models = []
        elif additional_reasoning_models and not all(
            isinstance(model, str) and model.strip() for model in additional_reasoning_models
        ):
            get_logger().warning(
                "Invalid additional_reasoning_effort_models in config; "
                "expected a list of model name strings. "
                "Ignoring it."
            )
            additional_reasoning_models = []
        # Store stripped names so exact-match checks against the model succeed even when the
        # config entries contain surrounding whitespace (validation above already used strip()).
        self.additional_reasoning_effort_models = [
            model.strip() for model in additional_reasoning_models
        ]

        # Models that support extended thinking (config override replaces the built-in list when non-empty)
        override = self._validated_model_name_list("claude_extended_thinking_models_override")
        self.claude_extended_thinking_models = override or CLAUDE_EXTENDED_THINKING_MODELS

        # Treat configured model ids as additional adaptive-only models. Add opaque Bedrock application
        # inference profile ARNs while preserving built-in detection for named models.
        self.claude_adaptive_thinking_models_override = self._validated_model_name_list(
            "claude_adaptive_thinking_models_override"
        )
        bedrock_overrides = [
            model
            for model in self._validated_model_name_list("claude_adaptive_thinking_models_override", global_settings)
            if model.startswith("bedrock/") or re.match(r"^arn:[^:]+:bedrock:", model)
        ]
        if bedrock_overrides and global_settings.config.get("enable_claude_adaptive_thinking", False):
            litellm.register_model({
                model: {
                    "litellm_provider": "bedrock",
                    "mode": "chat",
                    "supports_adaptive_thinking": True,
                }
                for model in bedrock_overrides
            })

        # Models that require streaming
        self.streaming_required_models = STREAMING_REQUIRED_MODELS
        self.force_streaming_provider = str(
            getattr(get_settings().litellm, "force_streaming_custom_llm_provider", "") or ""
        ).strip().lower()
        raw_force_streaming_api_base_substrings = getattr(
            get_settings().litellm, "force_streaming_api_base_substrings", []
        )
        if isinstance(raw_force_streaming_api_base_substrings, (list, tuple, set)):
            self.force_streaming_api_base_substrings = [
                str(value).strip().lower()
                for value in raw_force_streaming_api_base_substrings
                if value is not None and str(value).strip()
            ]
        else:
            if raw_force_streaming_api_base_substrings:
                get_logger().warning(
                    "LITELLM.FORCE_STREAMING_API_BASE_SUBSTRINGS must be a list, tuple, or set. "
                    "Ignoring invalid value."
                )
            self.force_streaming_api_base_substrings = []

    @staticmethod
    def _litellm_otel_callback_enabled() -> bool:
        """True when litellm's built-in OpenTelemetry callback is registered."""
        return any(
            "otel" in (getattr(litellm, name, None) or [])
            for name in ("callbacks", "success_callback", "failure_callback", "service_callback")
        )

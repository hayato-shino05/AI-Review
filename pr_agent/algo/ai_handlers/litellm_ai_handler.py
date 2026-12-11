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

import httpx
import litellm
import openai
from litellm import acompletion
from tenacity import retry, retry_if_exception, stop_after_attempt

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
    GPT6_MODELS_WITHOUT_NONE_EFFORT,
    GPT6_OPENROUTER_ROUTING_SUFFIXES,  # noqa: F401  (module attribute re-exported for callers of this module)
    GPT6_SOL_TIER_MODELS,
    GROK_REASONING_EFFORT_LEVELS,  # noqa: F401  (module attribute re-exported for callers of this module)
    STREAMING_REQUIRED_MODELS,
    USER_MESSAGE_ONLY_MODELS,
    normalize_litellm_model,
)
from pr_agent.algo.ai_handlers.base_ai_handler import BaseAiHandler
from pr_agent.algo.ai_handlers.cloud_auth import (
    _BEDROCK_MANTLE_ORIGINAL_SIGNER,  # noqa: F401  (module attribute asserted by tests)
    _BEDROCK_MANTLE_ORIGINAL_TOKEN_RESOLVER,  # noqa: F401  (module attribute asserted by tests)
    _SDK_HEADER_MARKER,  # noqa: F401  (module attribute asserted by tests)
    AWS_CREDENTIAL_CHAIN_ENV_VARS,  # noqa: F401  (module attribute re-exported for callers of this module)
    AWS_REQUEST_CREDENTIAL_KEYS,
    AWS_REQUEST_ENDPOINT_ENV_VARS,  # noqa: F401  (module attribute re-exported for callers of this module)
    AWS_REQUEST_PROVIDERS,  # noqa: F401  (module attribute re-exported for callers of this module)
    AZURE_OIDC_ENV_VARS,
    BEDROCK_MANTLE_REQUEST_BODY_EXCLUDED_KEYS,  # noqa: F401  (module attribute asserted by tests)
    BEDROCK_MANTLE_REQUEST_CONTEXT_KEYS,
    DUMMY_LITELLM_API_KEY,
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
    _anthropic_request_auth_token,
    _azure_ad_responses_request,
    _azure_ai_native_transport,
    _azure_oidc_entra_provider,  # noqa: F401  (module attribute asserted by tests)
    _azure_oidc_request,
    _bedrock_mantle_block_bearer,
    _bedrock_mantle_request_credentials,
    _bedrock_mantle_resolve_bearer_token,  # noqa: F401  (module attribute asserted by tests)
    _bedrock_mantle_sign_request,  # noqa: F401  (module attribute asserted by tests)
    _CapturedSDKHeader,  # noqa: F401  (module attribute asserted by tests)
    _check_sdk_marker_collision,
    _databricks_request_keyless,
    _exchange_azure_oidc_token,
    _get_bedrock_model_region,
    _google_cloud_sdk,
    _guard_request_routing_globals,  # noqa: F401  (module attribute re-exported for callers of this module)
    _has_live_provider_api_key_environment,  # noqa: F401  (module attribute re-exported for callers of this module)
    _has_provider_api_key_global,  # noqa: F401  (module attribute re-exported for callers of this module)
    _install_anthropic_auth_token_bridge,
    _install_azure_oidc_bridge,
    _install_bedrock_mantle_signer_bridge,
    _install_databricks_keyless_bridge,
    _install_raw_api_key_guard_bridge,
    _install_raw_api_key_guard_override_bridge,
    _install_sdk_header_bridge,
    _install_vertex_default_adc_bridge,
    _install_vertex_executable_guard,
    _install_vertex_impersonated_credentials_bridge,
    _install_vertex_wif_project_bridge,
    _is_cloudflare_gateway,
    _is_openai_compatible_request_provider,  # noqa: F401  (module attribute re-exported for callers of this module)
    _load_vertex_default_adc,  # noqa: F401  (module attribute asserted by tests)
    _merge_sdk_headers,
    _raw_api_key_guard_auth,
    _raw_api_key_guard_provider,
    _raw_guard_has_header_only_auth,  # noqa: F401  (module attribute asserted by tests)
    _request_local_openai_headers,
    _require_litellm_interface,
    _resolve_bedrock_mantle_bearer_token,  # noqa: F401  (module attribute asserted by tests)
    _sdk_request_headers,
    _SDKHeaderLoggingProxy,  # noqa: F401  (module attribute asserted by tests)
    _SDKHeaderSnapshot,  # noqa: F401  (module attribute asserted by tests)
    _sign_bedrock_mantle_request,  # noqa: F401  (module attribute asserted by tests)
    _snapshot_cloud_sdk_project,
    _uses_openai_responses_transport,
    _uses_openai_text_completion_transport,  # noqa: F401  (module attribute asserted by tests)
    _uses_provider_api_key,  # noqa: F401  (module attribute re-exported for callers of this module)
    _vertex_aws_credentials_from_snapshot,  # noqa: F401  (module attribute asserted by tests)
    _vertex_project_from_environment,  # noqa: F401  (module attribute re-exported for callers of this module)
    _vertex_request_active,
    _vertex_request_aws_environment,
    _vertex_request_credentials,
    _vertex_request_default_adc,
)
from pr_agent.algo.ai_handlers.litellm import AWSMixin, MessagesMixin, RequestMixin, RoutingMixin  # noqa: F401  (module attributes re-exported by this module)
from pr_agent.algo.ai_handlers.litellm.litellm_aws import AWS_PROVIDER_CALL_FALLBACK_MESSAGE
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
from pr_agent.algo.ai_handlers.litellm.litellm_routing import _strip_openai_azure_prefixes
from pr_agent.algo.ai_handlers.litellm_helpers import (
    EmptyTruncatedResponseError,
    _close_stream,
    _get_azure_ad_credential,
    _get_azure_ad_token,  # noqa: F401  (module attribute re-exported for callers of this module)
    _handle_streaming_response,
    _process_litellm_extra_body,
    _response_field,
    get_repetition_penalty,
)
from pr_agent.algo.prompt_fragments import render_skills_prefix  # noqa: F401  (module attribute re-exported for callers of this module)
from pr_agent.algo.run_details import _as_decimal_cost, record_ai_call
from pr_agent.algo.run_output import get_version
from pr_agent.algo.setting_utils import normalize_setting_list
from pr_agent.algo.skills_loader import get_skills_context  # noqa: F401  (module attribute re-exported for callers of this module)
from pr_agent.algo.url_safety import with_safe_redirects  # noqa: F401  (module attribute re-exported for callers of this module)
from pr_agent.algo.utils import ReasoningEffort
from pr_agent.config_loader import get_settings, get_verbosity_level, global_settings
from pr_agent.log import get_logger

MODEL_RETRIES = 2
AZURE_OIDC_AUTH_ENV_VARS = ("AZURE_CLIENT_SECRET", "AZURE_USERNAME", "AZURE_PASSWORD")


def _coerce_string_list_config(value):
    """Return a list-like config value while accepting env-style strings."""
    if not value:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    if isinstance(value, str):
        stripped_value = value.strip()
        if not stripped_value:
            return []
        if stripped_value.startswith("[") and stripped_value.endswith("]"):
            try:
                parsed_value = json.loads(stripped_value)
            except json.JSONDecodeError:
                return None
            if isinstance(parsed_value, list):
                return parsed_value
            return None
        return [model.strip() for model in stripped_value.split(",") if model.strip()]
    return None


def _configured_client_retries():
    """Per-call client retries: SHINO_LLM_NUM_RETRIES env, then config.num_retries, else 1.

    None is returned only for invalid values (= client defaults).

    Invalid values are logged and ignored rather than raised: this is read on the request
    path, and a config typo should not fail the run nor be wrapped and retried as an API
    error by the caller's exception handling.
    """
    # SHINO_LLM_NUM_RETRIES overrides config.num_retries; default 1 caps the
    # client's own per-call retries so they don't multiply the handler's retry
    # loop (see the kwargs["num_retries"] site in chat_completion).
    env_value = os.environ.get("SHINO_LLM_NUM_RETRIES")
    if env_value is not None and env_value.strip():
        value = env_value
    else:
        value = get_settings().config.get("num_retries", None)
        if value is None:
            return 1
    try:
        parsed = int(str(value).strip())
    except ValueError:
        get_logger().warning(f"Ignoring invalid num_retries value: {value!r}")
        return None
    if parsed < 0:
        get_logger().warning(f"Ignoring negative num_retries value: {parsed}")
        return None
    return parsed


def _should_retry_same_model(exc: BaseException) -> bool:
    """Whether chat_completion retries the SAME model, before falling back to fallback_models.

    With config.retry_same_model_on_timeout set to false, a timed-out call is handed to the
    fallback-models loop instead of being replayed on the model that just missed the deadline.
    Request validation errors also surface immediately rather than replaying the same request.
    An empty, length-truncated response is deterministic for the same request and cap, so it is
    not replayed unless config.retry_same_model_on_length enables it.
    """
    if isinstance(exc, (
        openai.RateLimitError,
        openai.BadRequestError,
        openai.UnprocessableEntityError,
        openai.AuthenticationError,
        openai.PermissionDeniedError,
    )):
        return False
    if isinstance(exc, openai.APITimeoutError):
        return _as_bool(get_settings().config.get("retry_same_model_on_timeout", True), default=True)
    if isinstance(exc, EmptyTruncatedResponseError):
        return _as_bool(get_settings().config.get("retry_same_model_on_length", False), default=False)
    return isinstance(exc, openai.APIError)


class LiteLLMAIHandler(RoutingMixin, AWSMixin, RequestMixin, BaseAiHandler):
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

    def prepare_logs(self, response, system, user, resp, finish_reason):
        response_log = response.dict().copy()
        response_log['system'] = system
        response_log['user'] = user
        response_log['output'] = resp
        response_log['finish_reason'] = finish_reason
        if hasattr(self, 'main_pr_language'):
            response_log['main_pr_language'] = self.main_pr_language
        else:
            response_log['main_pr_language'] = 'unknown'
        return response_log

    @staticmethod
    def _record_completion_metadata(response, model=None, display_model=None) -> None:
        """Count a successful call and synchronously collect usage-based cost when possible."""
        usage = _response_field(response, "usage")

        cost_usd = None
        if get_settings().get("config.output_run_cost", False):
            # The guard covers the whole cost block, not just completion_cost:
            # reading inline costs and probing usage call model_dump() on
            # provider-specific objects, and a cost estimate must never fail a
            # call that already succeeded and was billed.
            try:
                cost_usd = LiteLLMAIHandler._read_positive_response_cost(response, usage)
                if cost_usd is None and model and LiteLLMAIHandler._has_priceable_usage(usage):
                    # Preserve LiteLLM's full usage object so completion_cost can price cache,
                    # reasoning, and provider-specific categories. Convert the small completed
                    # stream wrapper to a dictionary while retaining `response.usage`.
                    cost_response = response
                    if not isinstance(response, dict) and not hasattr(response, "model_dump"):
                        cost_response = response.dict()
                    base_models = get_settings().get("litellm.base_models") or {}
                    base_model = base_models.get(model) if isinstance(base_models, dict) else None
                    extra = {"base_model": base_model} if base_model else {}
                    cost_usd = litellm.completion_cost(completion_response=cost_response, model=model, **extra)
            except Exception as e:
                # Treat missing model pricing or insufficient usage as an unavailable call cost.
                # Retain the successful call so the collector marks the aggregate safely.
                get_logger().debug(f"Unable to estimate API cost for model {model}: {type(e).__name__}")

        recorded_model = display_model if display_model is not None else model
        record_ai_call(usage, model=recorded_model, cost_usd=cost_usd)

    @staticmethod
    def _read_positive_response_cost(response, usage):
        """Read a finalized inline cost, rejecting zero placeholders and invalid values."""
        candidates = [
            _response_field(usage, "response_cost"),
            _response_field(usage, "cost"),
        ]

        hidden_params = _response_field(response, "_hidden_params")
        if hasattr(hidden_params, "model_dump"):
            hidden_params = hidden_params.model_dump()
        if isinstance(hidden_params, dict):
            candidates.append(hidden_params.get("response_cost"))

        for candidate in candidates:
            decimal_cost = _as_decimal_cost(candidate)
            if decimal_cost is not None:
                return decimal_cost
        return None

    @staticmethod
    def _has_priceable_usage(usage) -> bool:
        """Return true when finalized usage reports a positive token count.

        Only token counters gate pricing: provider extras such as Groq's timing
        floats (queue_time, prompt_time) are not billable quantities, and letting
        them pass would send zero-token usage to completion_cost, which prices
        it as 0.0 instead of raising.
        """
        if usage is None:
            return False
        return any(
            isinstance(count, int) and not isinstance(count, bool) and count > 0
            for count in (
                _response_field(usage, "prompt_tokens"),
                _response_field(usage, "completion_tokens"),
                _response_field(usage, "total_tokens"),
            )
        )

    @staticmethod
    def _litellm_supports_reasoning(model: str) -> bool:
        """Probe litellm's bundled model metadata for reasoning support.

        The metadata lookup is exact per spelling, so a model id only resolves when
        the queried form is registered. The six Grok ids are registered only under
        the ``xai/`` provider prefix (and are also guaranteed by the caller via the
        GROK_REASONING_EFFORT_LEVELS registry, so they do not depend on map versions)
        and bare o3/o4/Gemini ids resolve directly. To mirror the old
        ``endswith("/<id>")`` membership, probe every suffix of the id (after
        stripping the leading ``openrouter/`` segment, whose provider-prefixed slugs
        can carry metadata for models this handler never routed there) plus the
        ``xai/``-prefixed bare name. Routing suffixes such as ``:nitro`` are stripped
        by the OpenRouter caller before this gate runs; for every other provider the
        full tagged id is kept, so a local ``ollama/o3:latest`` only resolves when its
        exact spelling is registered and does not fall through to the bare ``o3``
        entry. Claude models are excluded by the caller via _is_claude_family_model:
        litellm maps their reasoning_effort to a thinking token budget.

        The bundled cost map is consulted directly rather than via
        ``litellm.supports_reasoning``: that public helper resolves the model through
        ``get_llm_provider`` on every call, and provider resolution must stay out of
        this gate because the api key guard snapshots the resolved provider and its
        key. The map is also what #3475 pins through ``LITELLM_LOCAL_MODEL_COST_MAP``
        (now in every Dockerfile stage), so the reads are deterministic for the model
        ids this gate handles.
        """
        probe = model
        if probe.startswith("openrouter/"):
            probe = probe.removeprefix("openrouter/")
        segments = probe.split("/")
        candidates = []
        for i in range(len(segments)):
            candidates.append("/".join(segments[i:]))
            if i == len(segments) - 1:
                candidates.append(f"xai/{segments[-1]}")
        try:
            return any(
                LiteLLMAIHandler._model_cost_entry_supports_reasoning(candidate)
                for candidate in candidates
            )
        except Exception as e:
            get_logger().warning(
                f"Failed to probe litellm reasoning metadata for {model}: {e}"
            )
            return False

    @staticmethod
    def _model_cost_entry_supports_reasoning(model: str) -> bool:
        """Return whether the bundled cost map flags one exact model id as reasoning-capable.

        Mirrors ``litellm.supports_reasoning``'s field check for an entry that exists:
        only an explicit True counts. Missing entries and absent capability fields do
        not enable the reasoning-effort path; the caller probes every candidate spelling
        so a provider-prefixed model still resolves through its bare or ``xai/`` form.
        """
        entry = litellm.model_cost.get(model)
        return isinstance(entry, dict) and entry.get("supports_reasoning") is True

    @staticmethod
    def _capture_log_context(probe_key: str, message: str) -> dict:
        """Read the command and PR URL of the current request out of the logging context.

        The probe record is matched by identity, so a concurrent request adding
        its own sink at the same time cannot capture this request's context nor
        leak its own into it.
        """
        probe = object()
        captured_extra = []

        def capture_logs(logged_message):
            # Parsing the log message and context
            extra = logged_message.record.get("extra") or {}
            if extra.get(probe_key) is not probe:
                return
            log_entry = {}
            for key in ("command", "pr_url"):
                if extra.get(key) is not None:
                    log_entry[key] = extra[key]

            # Append the captured request context.
            captured_extra.append(log_entry)

        # Adding the custom sink to Loguru
        handler_id = get_logger().add(capture_logs)
        try:
            get_logger().debug(message, **{probe_key: probe})
        finally:
            get_logger().remove(handler_id)

        return captured_extra[0] if len(captured_extra) > 0 else {}

    def add_litellm_callbacks(self, kwargs) -> dict:
        context = self._capture_log_context(
            "litellm_callbacks_probe", "Capturing logs for litellm callbacks",
        )

        command = context.get("command", "unknown")
        pr_url = context.get("pr_url", "unknown")
        git_provider = get_settings().config.git_provider

        metadata = dict()
        callbacks = litellm.success_callback + litellm.failure_callback + litellm.service_callback
        if "langfuse" in callbacks:
            metadata.update({
                "trace_name": command,
                "tags": [git_provider, command, f'version:{get_version()}'],
                "trace_metadata": {
                    "command": command,
                    "pr_url": pr_url,
                },
            })
        if "langsmith" in callbacks:
            metadata.update({
                "run_name": command,
                "tags": [git_provider, command, f'version:{get_version()}'],
                "extra": {
                    "metadata": {
                        "command": command,
                        "pr_url": pr_url,
                    }
                },
            })

        # Adding the captured logs to the kwargs
        kwargs["metadata"] = metadata

        return kwargs

    def _get_request_user_field(self) -> str:
        """
        Build the value for the OpenAI-compatible "user" request field from the current
        logging context: a compact JSON string carrying the command and the PR URL,
        e.g. {"command":"improve","pr_url":"https://..."}. Returns an empty string when
        no context is available.
        """
        context = self._capture_log_context(
            "user_field_probe", "Capturing the request context for the user field",
        )
        if not context:
            return ""
        # Cap the individual values before serialization, so the result stays
        # valid JSON: slicing the serialized string could cut through closing
        # quotes and braces. 30 chars cover every tool command; 200 chars of
        # pr_url keep the total under 256 with the JSON overhead.
        for key, max_len in (("command", 30), ("pr_url", 200)):
            value = context.get(key)
            if isinstance(value, str) and len(value) > max_len:
                context[key] = value[:max_len]
        return json.dumps(context, separators=(",", ":"))

    @property
    def deployment_id(self):
        """
        Returns the deployment ID for the OpenAI API.
        """
        return get_settings().get("OPENAI.DEPLOYMENT_ID", None)

    async def chat_completion(self, model: str, system: str, user: str, temperature: float = 0.2, img_path: str = None):
        configured_deployment_id = self.deployment_id
        return await self._chat_completion_with_retry(
            model,
            system,
            user,
            temperature,
            img_path,
            configured_deployment_id=configured_deployment_id,
        )

    @retry(
        retry=retry_if_exception(_should_retry_same_model),
        stop=stop_after_attempt(MODEL_RETRIES),
        reraise=True,  # surface the provider's error; RetryError hides the reason
    )
    async def _chat_completion_with_retry(
        self,
        model: str,
        system: str,
        user: str,
        temperature: float = 0.2,
        img_path: str = None,
        *,
        configured_deployment_id: str | None,
    ):
        # Validate config-derived kwargs before the try/except below, so a malformed value raises a
        # ValueError config error instead of being wrapped as openai.APIError and retried.
        cache_control_injection_points = self._resolve_cache_control_injection_points()
        client_retries = _configured_client_retries()
        custom_llm_provider = self._custom_llm_provider
        user_model = model
        routed_model = self._route_model_for_request(user_model, custom_llm_provider, configured_deployment_id)
        completion_model = self._normalize_gpt5_model_for_request(routed_model, user_model, custom_llm_provider)
        request_provider = self._resolve_configured_request_provider(routed_model, custom_llm_provider)
        deployment_id = self._request_deployment_id(routed_model, request_provider, configured_deployment_id)
        if img_path:
            # Finish external image I/O before validating mutable credential fallbacks.
            image_error = await self._image_url_error(img_path)
            if image_error is not None:
                get_logger().error(image_error)
                return image_error, "error"

        _aws_imds = self._should_use_aws_imds(request_provider)
        stream_cleanup = [] if _aws_imds else None
        fallback_kwargs = None
        async with self._snapshot_aws_request_credentials(_aws_imds, stream_cleanup=stream_cleanup) as (
            aws_request_credentials,
            aws_can_fallback,
        ):
            # Resolve credentials before the retry-wrapped inference block. In
            # particular, Azure AD refresh failures are authentication errors and
            # should not be converted to retryable OpenAI API errors below.
            provider_request_params = await self._get_provider_request_params_async(
                routed_model,
                provider=request_provider,
                transport_provider=custom_llm_provider or None,
                transport_model=deployment_id or completion_model,
                aws_request_credentials=aws_request_credentials,
            )
            try:
                resp, finish_reason = None, None
                # Azure mode rewrites only OpenAI models. Explicit non-OpenAI provider
                # prefixes must remain intact in multi-provider configurations.
                model = completion_model
                openrouter_model = self._canonical_openrouter_model(model, request_provider)
                family_model = openrouter_model.rsplit(":", 1)[0] if openrouter_model else model
                capability_model = (
                    family_model
                    if openrouter_model and openrouter_model.endswith((":nitro", ":floor"))
                    else openrouter_model or model
                )
                normalized_system, user = self.normalize_request_prompts(model, system, user)
                if normalized_system != system:
                    get_logger().warning(
                        "Empty system prompt for claude model. Adding a newline character to prevent OpenAI API error.")
                system = normalized_system
                messages = self.build_request_messages(
                    model,
                    system,
                    user,
                    image_path=img_path,
                )
                self._split_system_prompt_for_skills_cache(messages, model, cache_control_injection_points)

                thinking_kwargs_gpt5 = None
                openrouter_reasoning_effort = None
                # Detect GPT-5 family regardless of provider prefix(es) on the model name.
                # Users sometimes put a provider prefix in config (e.g. "openai/gpt-5.1-codex-max"),
                # and Azure mode auto-prepends "azure/", which together can produce stacked prefixes
                # like "azure/openai/gpt-5...". Without normalization the GPT-5 path is skipped and
                # litellm rejects the request with UnsupportedParamsError for temperature=0.2.
                gpt6_model = self._gpt6_model_name(family_model.removeprefix("openrouter/"))
                preserved_gpt6_alias = (
                    bool(openrouter_model) and family_model.endswith("_thinking")
                    and gpt6_model in GPT6_SOL_TIER_MODELS
                )
                non_native_gpt6_model = (
                    (request_provider not in ("openai", "azure", "azure_ai", "openrouter")
                     or custom_llm_provider in ("azure_text", "text-completion-openai")
                     or family_model.startswith(("azure_text/", "text-completion-openai/")))
                    and (gpt6_model or family_model.rsplit("/", 1)[-1].removesuffix("_thinking"))
                    in GPT6_SOL_TIER_MODELS
                )
                if non_native_gpt6_model or preserved_gpt6_alias:
                    gpt6_model = None
                is_gpt6_model = gpt6_model is not None
                is_gpt5_model = self._is_gpt5_model(family_model)
                if is_gpt5_model or is_gpt6_model:
                    # Use configured reasoning_effort or default to MEDIUM.
                    effort = self._validate_reasoning_effort(self._default_reasoning_effort)
                    lookup_model = _strip_openai_azure_prefixes(
                        family_model.removeprefix("openrouter/")
                    ).removesuffix("_thinking")

                    if is_gpt6_model and (
                        effort == ReasoningEffort.MINIMAL.value
                        or (gpt6_model in GPT6_MODELS_WITHOUT_NONE_EFFORT and effort == ReasoningEffort.NONE.value)
                    ):
                        get_logger().info(
                            f"{gpt6_model} does not support reasoning_effort='{effort}'; using 'low'"
                        )
                        effort = ReasoningEffort.LOW.value
                    elif gpt6_model in GPT6_SOL_TIER_MODELS and request_provider in ("azure", "azure_ai") and (
                        effort == ReasoningEffort.MAX.value
                    ):
                        get_logger().info(f"{gpt6_model} on Azure Chat Completions uses 'xhigh' instead of 'max'")
                        effort = ReasoningEffort.XHIGH.value
                    elif not is_gpt6_model and effort == ReasoningEffort.MAX.value:
                        # 'max' is this project's own alias for "the most reasoning available",
                        # already translated on the Grok and OpenRouter paths. GPT-5.2 and later
                        # name that level 'xhigh'; litellm reports supports_xhigh_reasoning_effort
                        # false for gpt-5 and gpt-5.1, so those are clamped to 'high' instead.
                        # Supported GPT-6 models accept 'max' natively and are handled above.
                        try:
                            supports_xhigh = litellm.get_model_info(lookup_model).get(
                                "supports_xhigh_reasoning_effort"
                            )
                        except Exception:
                            # An unknown model is not evidence that 'xhigh' is unsupported; keep it.
                            get_logger().debug(
                                f"litellm.get_model_info could not resolve model '{lookup_model}'"
                            )
                            supports_xhigh = None
                        if supports_xhigh is False:
                            effort = ReasoningEffort.HIGH.value
                            get_logger().info(
                                f"{lookup_model} does not support reasoning_effort='xhigh'; "
                                "using 'high' for reasoning_effort='max'"
                            )
                        else:
                            effort = ReasoningEffort.XHIGH.value
                            get_logger().info(
                                "GPT-5 models name their top reasoning level 'xhigh'; "
                                "using 'xhigh' for reasoning_effort='max'"
                            )
                    elif not is_gpt6_model and effort == ReasoningEffort.MINIMAL.value:
                        # From LiteLLM 1.102.0 the bundled model map marks 'minimal' unsupported
                        # for gpt-5.1, gpt-5.2, gpt-5.4 and newer base models (bare gpt-5 still
                        # takes it), and litellm raises UnsupportedParamsError for that value. Clamp
                        # to 'low' only when the metadata says so; unknown models keep 'minimal'.
                        # GPT-6 Astra is clamped to 'low' in the first branch.
                        try:
                            supports_minimal = litellm.get_model_info(lookup_model).get(
                                "supports_minimal_reasoning_effort"
                            )
                        except Exception:
                            get_logger().debug(
                                f"litellm.get_model_info could not resolve model '{lookup_model}'"
                            )
                            supports_minimal = None
                        if supports_minimal is False:
                            effort = ReasoningEffort.LOW.value
                            get_logger().info(
                                f"{lookup_model} does not support reasoning_effort='minimal'; "
                                "using 'low'"
                            )

                    if openrouter_model:
                        openrouter_reasoning_effort = effort
                    elif gpt6_model in GPT6_SOL_TIER_MODELS and (
                        effort == ReasoningEffort.XHIGH.value
                        or (request_provider in ("azure", "azure_ai") and effort == ReasoningEffort.NONE.value)
                    ):
                        # LiteLLM's bundled fallback map lacks these models and rejects xhigh/azure-none.
                        thinking_kwargs_gpt5 = {"extra_body": {"reasoning_effort": effort}}
                    else:
                        thinking_kwargs_gpt5 = {
                            "reasoning_effort": effort,
                            "allowed_openai_params": ["reasoning_effort"],
                        }
                    model_family = "GPT-6" if is_gpt6_model else "GPT-5"
                    get_logger().info(f"Using reasoning_effort='{effort}' for {model_family} model")
                # Currently, some models do not support a separate system and user prompts
                if self._uses_user_message_only(model) or get_settings().config.custom_reasoning_model:
                    user = f"{system}\n\n\n{user}"
                    system = ""
                    get_logger().info(f"Using model {model}, combining system and user prompts")

                # Build request kwargs after normalizing the model and messages so credentials and
                # endpoints can be selected for the provider that will actually receive this call.
                kwargs = {
                    "model": model,
                    "messages": messages,
                    "timeout": get_settings().config.ai_timeout,
                }
                if deployment_id:
                    kwargs["deployment_id"] = deployment_id
                kwargs.update(provider_request_params)

                # Caps the completion client's own per-call retries, which otherwise
                # multiply this handler's retry attempts. Parsed before the request
                # try/except (see _configured_client_retries).
                if client_retries is not None:
                    kwargs["num_retries"] = client_retries
                    kwargs["max_retries"] = client_retries

                # Add temperature only if the model supports it. Support comes from
                # litellm's parameter metadata (probed over suffix forms, mirroring the
                # reasoning_effort gate) and config.no_temperature_models as the operator
                # override for endpoints litellm does not know or providers that reject
                # temperature despite the metadata. Adaptive-thinking Claude models
                # (Opus 4.7/4.8 and Opus/Sonnet/Fable 5) never receive it, matching the
                # sampling-parameter removal of _configure_claude_adaptive_thinking.
                # OpenRouter :nitro/:floor routing shortcuts are ignored for temperature
                # capability checks; model retains the routed id for the actual request.
                # The probe receives the api-key-guard-resolved provider so it skips the
                # probe's own bare-model resolution; the api key snapshot itself is
                # untouched (see the guard tests).
                if (
                    not get_settings().config.custom_reasoning_model
                    and not any(
                        candidate == no_temp_model or candidate.endswith("/" + no_temp_model)
                        for candidate in (model, capability_model)
                        for no_temp_model in self.no_temperature_models
                    )
                    and not self._model_uses_adaptive_thinking(model)
                    and self._litellm_supports_temperature(
                        capability_model,
                        request_provider or custom_llm_provider or None,
                    )
                ):
                    # get_logger().info(f"Adding temperature with value {temperature} to model {model}.")
                    kwargs["temperature"] = temperature

                if thinking_kwargs_gpt5:
                    kwargs.update(thinking_kwargs_gpt5)
                if is_gpt5_model or is_gpt6_model:
                    kwargs.pop('temperature', None)

                reasoning_model = openrouter_model if preserved_gpt6_alias else family_model
                # Add reasoning_effort if the model supports it. Support comes from
                # litellm's bundled model metadata (probed over suffix forms so bare,
                # provider-prefixed, and OpenRouter :nitro/:floor variants all resolve),
                # the GROK_REASONING_EFFORT_LEVELS registry (source of truth for the Grok
                # ids, which older bundled maps do not all list), and
                # config.additional_reasoning_effort_models as the operator escape hatch
                # for endpoints litellm does not know. Claude models are excluded because
                # their reasoning is driven by the dedicated
                # enable_claude_extended/adaptive_thinking settings. Skip supported GPT-5/GPT-6
                # models here so a config-registered model cannot overwrite the
                # reasoning_effort normalization of its dedicated branch.
                reasoning_aliases = (
                    (reasoning_model, reasoning_model.removesuffix("_thinking"))
                    if non_native_gpt6_model and not preserved_gpt6_alias else (reasoning_model,)
                )
                if not (is_gpt5_model or is_gpt6_model) and (
                    self._grok_reasoning_levels_for(reasoning_model) is not None
                    or not non_native_gpt6_model
                    and not preserved_gpt6_alias
                    and not self._is_claude_family_model(reasoning_model)
                    and self._litellm_supports_reasoning(reasoning_model)
                    or any(
                        candidate == m or candidate.endswith("/" + m)
                        for candidate in reasoning_aliases for m in self.additional_reasoning_effort_models
                    )
                ):
                    config_effort = self._default_reasoning_effort
                    reasoning_effort = self._resolve_reasoning_effort(openrouter_model or model, config_effort)

                    if openrouter_model:
                        # LiteLLM rejects top-level reasoning_effort for some OpenRouter
                        # model IDs it does not mark as reasoning-capable; defer to
                        # OpenRouter's unified reasoning object below.
                        openrouter_reasoning_effort = reasoning_effort
                    else:
                        get_logger().info(f"Adding reasoning_effort with value {reasoning_effort} to model {model}.")
                        kwargs["reasoning_effort"] = reasoning_effort
                        # Whitelist reasoning_effort through allowed_openai_params when
                        # LiteLLM omits it from the params it reports for unknown or
                        # OpenAI-compatible gateway-prefixed model IDs. Merge into any
                        # existing allowed_openai_params instead of overwriting it.
                        try:
                            supported_params = litellm.get_supported_openai_params(
                                model=model,
                                custom_llm_provider=custom_llm_provider or None,
                            ) or []
                        except Exception:
                            supported_params = []
                        if "reasoning_effort" not in supported_params:
                            allowed_params = kwargs.get("allowed_openai_params") or []
                            if "reasoning_effort" not in allowed_params:
                                kwargs["allowed_openai_params"] = [*allowed_params, "reasoning_effort"]

                # https://docs.anthropic.com/en/docs/build-with-claude/extended-thinking
                adaptive_thinking_enabled = self._claude_thinking_controls["enable_claude_adaptive_thinking"]
                extended_thinking_enabled = self._claude_thinking_controls["enable_claude_extended_thinking"]
                claude_thinking_mode = self._claude_thinking_mode(model)
                if claude_thinking_mode == "adaptive":
                    kwargs = self._configure_claude_adaptive_thinking(model, kwargs)
                elif claude_thinking_mode == "extended":
                    kwargs = self._configure_claude_extended_thinking(model, kwargs)
                elif claude_thinking_mode == "unsupported_extended":
                    get_logger().warning(
                        f"Skipping extended thinking for {model}: adaptive-only models reject "
                        f"budget_tokens. Enable config.enable_claude_adaptive_thinking instead."
                    )
                elif adaptive_thinking_enabled or extended_thinking_enabled:
                    message = (
                        f"No thinking configuration applied for model {model}: adaptive thinking "
                        f"requires a recognized claude 5 model name in the id and extended "
                        f"thinking requires exact membership in claude_extended_thinking_models."
                    )
                    if "arn:aws:bedrock:" in model:
                        message += (
                            " For a Bedrock inference profile, add the ARN to "
                            "config.claude_adaptive_thinking_models_override."
                        )
                    get_logger().warning(message)

                # Optional output token limit; 0 = unset. Without max_tokens some
                # providers apply a low service-side default (Bedrock Converse: 4096,
                # which reasoning can fully consume, returning empty content).
                # setdefault keeps the extended-thinking limit authoritative.
                max_output_tokens = self._resolve_output_token_limit(model, openrouter_model)
                if max_output_tokens > 0:
                    output_limit_provider = (
                        custom_llm_provider
                        if custom_llm_provider in ("azure_text", "text-completion-openai")
                        else request_provider
                    )
                    kwargs.setdefault(
                        self._output_token_limit_param(capability_model, output_limit_provider), max_output_tokens
                    )

                if get_settings().litellm.get("enable_callbacks", False):
                    kwargs = self.add_litellm_callbacks(kwargs)

                seed = get_settings().config.get("seed", -1)
                if temperature > 0 and seed >= 0:
                    raise ValueError(f"Seed ({seed}) is not supported with temperature ({temperature}) > 0")
                elif seed >= 0:
                    get_logger().info(f"Using fixed seed of {seed}")
                    kwargs["seed"] = seed

                if self.repetition_penalty:
                    kwargs["repetition_penalty"] = self.repetition_penalty

                # Support for custom OpenAI body fields (e.g., Flex Processing)
                kwargs = _process_litellm_extra_body(kwargs)

                # Optional provider-side request attribution: when config.add_user_to_requests
                # is enabled, send the current command and PR URL in the OpenAI-compatible
                # "user" field, so provider logs and usage exports can be attributed to a
                # specific PR without timestamp correlation (OpenRouter shows it as
                # "external_user" and includes it in the activity export). Disabled by
                # default: it shares request-attribution data with the model provider.
                if get_settings().config.get("add_user_to_requests", False):
                    request_user = self._get_request_user_field()
                    if request_user:
                        try:
                            supported_params = litellm.get_supported_openai_params(model=model) or []
                        except Exception:
                            supported_params = []
                        if "user" in supported_params:
                            kwargs["user"] = request_user
                        elif openrouter_model:
                            # LiteLLM's OpenRouter transformation does not forward the
                            # standard "user" parameter; extra_body reaches the
                            # OpenAI-compatible request body verbatim.
                            user_extra_body = kwargs.get("extra_body") or {}
                            user_extra_body["user"] = request_user
                            kwargs["extra_body"] = user_extra_body
                        else:
                            # Providers whose parameter mapping does not accept "user"
                            # (e.g. gemini, deepseek) would reject the request when
                            # litellm.drop_params is off: skip the field instead of
                            # breaking the call.
                            get_logger().debug(
                                f"add_user_to_requests: user field unsupported for {model}, skipped")

                # Anthropic prompt caching via LiteLLM's cache_control_injection_points. The value
                # is validated before the try/except (see above) so a malformed config surfaces as
                # a ValueError instead of being retried. The kwarg is Anthropic-specific (Claude via
                # the Anthropic API, Bedrock or Vertex), so gate the forwarding on the model to
                # avoid passing an unsupported param to other providers when litellm.drop_params is
                # off. The pre-call warning runs for every configured model instead, so an operator
                # who misconfigures an aliased or non-Anthropic model gets a signal rather than a
                # silently skipped debug line. setdefault guards against overwriting a value already
                # merged into kwargs.
                if cache_control_injection_points:
                    if self._is_claude_model(model):
                        kwargs.setdefault("cache_control_injection_points", cache_control_injection_points)
                    self._warn_prompt_cache_conditions(
                        model, system, user, cache_control_injection_points, request_provider=request_provider
                    )

                # Classic `bedrock/` calls use model_id for Bedrock Runtime inference profiles.
                # Bedrock Mantle uses Projects, so `bedrock_mantle/` intentionally omits it.
                bedrock_model_id = self._bedrock_model_id_for(model)
                if bedrock_model_id and request_provider == "bedrock":
                    kwargs["model_id"] = bedrock_model_id
                    get_logger().info(f"Using Bedrock custom inference profile: {bedrock_model_id}")

                # OpenRouter provider routing, reasoning control and output cap.
                # Registered reasoning models inherit config.reasoning_effort when
                # no OpenRouter-specific effort or token budget is configured.
                if openrouter_model:
                    kwargs = self._apply_openrouter_request_controls(
                        openrouter_model,
                        kwargs,
                        openrouter_reasoning_effort,
                    )

                get_logger().debug("Prompts", artifact={"system": system, "user": user})

                if get_verbosity_level() >= 2:
                    get_logger().info(f"\nSystem prompt:\n{system}")
                    get_logger().info(f"\nUser prompt:\n{user}")

                # Optional fixed provider override, so a raw hosted model id reaches the
                # provider unchanged instead of being rewritten by LiteLLM's prefix inference.
                if custom_llm_provider:
                    kwargs["custom_llm_provider"] = custom_llm_provider

                # Get completion with automatic streaming detection
                resp, finish_reason, response_obj = await self._get_completion(
                    _stream_cleanup=stream_cleanup, **kwargs,
                )

            except openai.RateLimitError as e:
                get_logger().error(f"Rate limit error during LLM inference: {e}")
                raise
            except openai.APIError as e:
                if aws_can_fallback:
                    if not self._aws_imds_fell_back:
                        self._activate_static_aws_fallback()
                        get_logger().warning(f"{AWS_PROVIDER_CALL_FALLBACK_MESSAGE}: {type(e).__name__}")
                    fallback_credentials = dict(self._aws_active_creds)
                    request_region = kwargs.get("aws_region_name")
                    for key in AWS_REQUEST_CREDENTIAL_KEYS:
                        kwargs.pop(key, None)
                    kwargs.update(fallback_credentials)
                    if request_region and (
                        request_provider == "bedrock_mantle"
                        or (request_provider == "bedrock" and _get_bedrock_model_region(
                            kwargs["model"], kwargs.get("model_id"),
                        ))
                    ):
                        kwargs["aws_region_name"] = request_region
                    fallback_kwargs = kwargs
                else:
                    get_logger().warning(f"Error during LLM inference: {e}")
                    raise
            except Exception as e:
                get_logger().warning(f"Unknown error during LLM inference: {e}")
                raise openai.APIError(
                    str(e),
                    request=httpx.Request("POST", model),
                    body=None,
                ) from e

        if fallback_kwargs is not None:
            fallback_stream_cleanup = []
            async with self._snapshot_aws_request_credentials(
                _aws_imds, stream_cleanup=fallback_stream_cleanup,
            ):
                resp, finish_reason, response_obj = await self._get_completion(
                    _stream_cleanup=fallback_stream_cleanup, **fallback_kwargs,
                )

        # Post-response bookkeeping happens outside the Bedrock IMDS lock above: it
        # touches no os.environ credentials, and in IMDS mode the lock serializes
        # every concurrent call, so holding it through logging and cost pricing
        # would make each waiting coroutine pay for them serially.
        get_logger().debug(f"\nAI response:\n{resp}")

        # log the full response for debugging
        response_log = self.prepare_logs(response_obj, system, user, resp, finish_reason)
        get_logger().debug("Full_response", artifact=response_log)

        # for CLI debugging
        if get_verbosity_level() >= 2:
            get_logger().info(f"\nAI response:\n{resp}")

        self._record_completion_metadata(response_obj, model=model, display_model=user_model)

        return resp, finish_reason

    async def probe_completion(self, model: str, *, max_tokens: int = 10, timeout: int = 10, _completion=None) -> None:
        """Preserve the single-call health probe using request-local credentials."""
        custom_llm_provider = self._custom_llm_provider
        configured_deployment_id = self.deployment_id
        routed_model = self._route_model_for_request(model, custom_llm_provider, configured_deployment_id)
        request_provider = self._resolve_configured_request_provider(routed_model, custom_llm_provider)
        deployment_id = self._request_deployment_id(routed_model, request_provider, configured_deployment_id)
        use_aws_imds = self._should_use_aws_imds(request_provider)
        stream_cleanup = [] if use_aws_imds else None
        async with self._snapshot_aws_request_credentials(
            use_aws_imds, stream_cleanup=stream_cleanup,
        ) as (
            aws_request_credentials,
            _,
        ):
            completion_model = self._normalize_gpt5_model_for_request(
                routed_model, model, custom_llm_provider
            )
            capability_model = self._canonical_openrouter_model(completion_model, request_provider) or completion_model
            if capability_model.startswith("openrouter/") and capability_model.endswith((":nitro", ":floor")):
                capability_model = capability_model.rsplit(":", 1)[0]
            output_limit_param = self._output_token_limit_param(
                capability_model,
                custom_llm_provider
                if custom_llm_provider in ("azure_text", "text-completion-openai")
                else request_provider,
            )
            kwargs = {
                "model": completion_model,
                "messages": [{"role": "system", "content": "Say ping"}],
                output_limit_param: max_tokens,
                "timeout": timeout,
            }
            if deployment_id:
                kwargs["deployment_id"] = deployment_id
            kwargs.update(await self._get_provider_request_params_async(
                routed_model,
                provider=request_provider,
                transport_provider=custom_llm_provider or None,
                transport_model=deployment_id or kwargs["model"],
                aws_request_credentials=aws_request_credentials,
            ))
            if custom_llm_provider:
                kwargs["custom_llm_provider"] = custom_llm_provider
            probe_model_id = self._bedrock_model_id_for(model)
            if probe_model_id and request_provider == "bedrock":
                kwargs["model_id"] = probe_model_id
            streaming = self._requires_streaming(kwargs["model"]) or self._force_streaming_for_request(
                custom_llm_provider, kwargs.get("api_base")
            )
            if streaming:
                kwargs["stream"] = True
                kwargs["stream_options"] = {"include_usage": True}
            kwargs["model"] = normalize_litellm_model(kwargs["model"], custom_llm_provider)
            response = await self._acompletion(_completion=_completion, **kwargs)
            if streaming or hasattr(response, "__aiter__"):
                try:
                    async for _ in response:
                        pass
                finally:
                    if stream_cleanup is None:
                        await _close_stream(response)
                    else:
                        stream_cleanup.append(response)

    async def _get_completion(self, *, _stream_cleanup=None, **kwargs):
        """
        Wrapper that automatically handles streaming for required models.
        """
        model = kwargs["model"]
        custom_llm_provider = str(kwargs.get("custom_llm_provider") or "").strip().lower()
        # Double the prefix so LiteLLM strips its provider prefix but preserves
        # OpenRouter's native router ID; leave other explicit providers unchanged.
        kwargs["model"] = normalize_litellm_model(model, custom_llm_provider)
        force_streaming = self._force_streaming_for_request(custom_llm_provider, kwargs.get("api_base"))

        # Some OpenAI-compatible endpoints can return an empty-string
        # finish_reason on non-streaming responses, which LiteLLM rejects during
        # response normalization. Streaming avoids that conversion path.
        if self._requires_streaming(model) or force_streaming:
            kwargs["stream"] = True
            kwargs["stream_options"] = {"include_usage": True}
            if force_streaming and not self._requires_streaming(model):
                get_logger().info(
                    f"Using streaming mode for model {model} "
                    "due to OpenAI-compatible endpoint compatibility"
                )
            else:
                get_logger().info(f"Using streaming mode for model {model}")
            response = await self._acompletion(**kwargs)
            if _stream_cleanup is None:
                return await _handle_streaming_response(response, model=model)
            return await _handle_streaming_response(response, model=model, stream_cleanup=_stream_cleanup)
        else:
            response = await self._acompletion(**kwargs)
            if response is None or len(response["choices"]) == 0:
                raise openai.APIError(
                    f"No choices in model response from {model}",
                    request=httpx.Request("POST", model),
                    body=None,
                )
            content = response["choices"][0]['message']['content']
            finish_reason = response["choices"][0]["finish_reason"]
            if not content or (isinstance(content, str) and content.isspace()):
                get_logger().warning(
                    f"Empty content in model response, finish_reason: {finish_reason}")
                error_message = f"Empty content in model response (finish_reason: {finish_reason})"
                error_request = httpx.Request("POST", model)
                if finish_reason == "length":
                    raise EmptyTruncatedResponseError(
                        error_message,
                        request=error_request,
                        body=None,
                    )
                raise openai.APIError(
                    error_message,
                    request=error_request,
                    body=None,
                )
            return content, finish_reason, response

    async def _acompletion(
        self, _completion=None, _azure_oidc_guard=False, _azure_ad_guard=False, _raw_api_key_guard=False, **kwargs,
    ):
        """Call LiteLLM with any provider compatibility context scoped to this task."""
        _completion = _completion or acompletion
        if getattr(self, "_drop_params", None):
            kwargs.setdefault("drop_params", self._drop_params)
        custom_llm_provider = str(kwargs.get("custom_llm_provider") or "").strip().lower()
        provider = self._resolve_configured_request_provider(kwargs.get("model"), custom_llm_provider)
        transport = (
            custom_llm_provider
            or self._resolve_request_transport_provider(kwargs.get("model"))
            or provider
        )
        transport_model = kwargs.get("deployment_id") or kwargs.get("model")
        azure_ad_token = kwargs.get("azure_ad_token")
        oidc_selector = (
            azure_ad_token
            if isinstance(azure_ad_token, str) and azure_ad_token.startswith("oidc/")
            else None
        )
        companion_auth = (
            self._uses_captured_azure_companion_auth(provider)
            and not _is_cloudflare_gateway(kwargs.get("api_base"))
        )
        if provider == "azure_ai" and companion_auth:
            native_transport, native_model = _azure_ai_native_transport(transport, transport_model)
            if native_transport == "azure":
                # Keep Azure AI's captured credentials and public kwargs; only
                # select the bridge matching LiteLLM's downstream transport.
                provider = transport = native_transport
                transport_model = native_model
                _azure_ad_guard = _azure_ad_guard or _raw_api_key_guard
        ordinary_sdk_auth = (
            provider == "azure" and (azure_ad_token or companion_auth) and not oidc_selector
            and not _is_cloudflare_gateway(kwargs.get("api_base"))
            and _request_local_openai_headers(transport, model=transport_model) is not None
        )
        if provider == "azure" and azure_ad_token and kwargs.get("api_key") is not None:
            captured_key = self._captured_api_key("azure")
            model = kwargs.get("model", "")
            headers = dict(kwargs.get("headers") or {})
            guard_key = kwargs.get("api_key") == DUMMY_LITELLM_API_KEY and (self._azure_ad or not captured_key)
            cloudflare_key_branch = _is_cloudflare_gateway(kwargs.get("api_base"))
            if (
                (guard_key or cloudflare_key_branch)
                and (not oidc_selector or not _azure_oidc_guard or cloudflare_key_branch)
                and not (ordinary_sdk_auth and _azure_ad_guard)
                and (cloudflare_key_branch or (transport != "azure_text" and not model.startswith("azure_text/")))
                and not _uses_openai_responses_transport(transport_model, transport)
            ):
                for canonical in ("Authorization", "api-key"):
                    matches = [name for name in headers if name.lower() == canonical.lower()]
                    if matches:
                        value = headers[matches[-1]]
                        for name in matches:
                            del headers[name]
                        headers[canonical] = value
                if cloudflare_key_branch and (not guard_key or "api-key" in headers):
                    # Preserve the initial SDK alias/key choice, including its
                    # absent header; a later alias must not replace this identity.
                    sdk_token = self._azure_sdk_ad_token
                    headers.setdefault("Authorization", f"Bearer {sdk_token}" if sdk_token else openai.Omit())
                    headers.setdefault("api-key", openai.Omit() if sdk_token else kwargs["api_key"])
                elif guard_key:
                    # Azure v1 and Cloudflare can prefer the guard key over AD
                    # auth. Keep the guard, but choose auth through SDK headers.
                    if "Authorization" not in headers:
                        if azure_ad_token.startswith("oidc/"):
                            # Keep LiteLLM's pinned OIDC exchange/cache semantics;
                            # the selector must never become a Bearer credential.
                            azure_ad_token = await asyncio.to_thread(
                                _exchange_azure_oidc_token,
                                azure_ad_token,
                                dict(self._azure_oidc_environment),
                            )
                            kwargs["azure_ad_token"] = azure_ad_token
                        headers["Authorization"] = f"Bearer {azure_ad_token}"
                    headers.setdefault("api-key", openai.Omit())
                kwargs["headers"] = headers
        anthropic_token = None
        vertex_token = None
        vertex_active_token = None
        vertex_aws_token = None
        vertex_default_token = None
        databricks_token = None
        if provider == "vertex_ai":
            _install_vertex_executable_guard()
            adc_snapshot = self._vertex_gac_adc or self._vertex_default_adc
            if adc_snapshot is not None:
                _install_vertex_default_adc_bridge()
                kwargs.setdefault("vertex_credentials", adc_snapshot["cache_key"])
            vertex_credentials = kwargs.get("vertex_credentials")
            if adc_snapshot is not None and vertex_credentials == adc_snapshot["cache_key"]:
                vertex_credentials = adc_snapshot["info"]
            if isinstance(vertex_credentials, str):
                try:
                    vertex_credentials = json.loads(vertex_credentials)
                except (ValueError, TypeError):
                    vertex_credentials = None
            if isinstance(vertex_credentials, dict):
                source = vertex_credentials.get("credential_source")
                if (
                    vertex_credentials.get("type") == "external_account"
                    and isinstance(source, dict)
                    and "executable" in source
                ):
                    raise ValueError("Vertex executable credentials are incompatible with request isolation")
                _install_vertex_impersonated_credentials_bridge()
                if vertex_credentials.get("type") == "external_account":
                    _install_vertex_wif_project_bridge()
                vertex_token = _vertex_request_credentials.set(vertex_credentials)
            vertex_active_token = _vertex_request_active.set(True)
            vertex_aws_token = _vertex_request_aws_environment.set(self._vertex_aws_environment)
            vertex_default_token = _vertex_request_default_adc.set(adc_snapshot)
        if provider == "databricks":
            captured_key = self._captured_api_key("databricks")
            keyless = kwargs.get("api_key") == DUMMY_LITELLM_API_KEY and not captured_key
            if keyless:
                _install_databricks_keyless_bridge()
            databricks_token = _databricks_request_keyless.set(keyless)
        if provider == "anthropic":
            _install_anthropic_auth_token_bridge()
            captured_key = self._captured_api_key("anthropic")
            anthropic_token = _anthropic_request_auth_token.set({
                "auth_token": getattr(self, "_anthropic_auth_token", None),
                "generated_guard": kwargs.get("api_key") == DUMMY_LITELLM_API_KEY and not captured_key,
            })
        sdk_token = None
        if _request_local_openai_headers(transport, model=transport_model) is not None:
            if kwargs.get("client") is not None:
                raise ValueError("Externally supplied SDK clients cannot guarantee request header isolation")
            _install_sdk_header_bridge()
            explicit_headers = _merge_sdk_headers(kwargs.get("headers") or {}, kwargs.get("extra_headers") or {})
            _check_sdk_marker_collision(explicit_headers)
            sdk_token = _sdk_request_headers.set({
                **self._sdk_header_defaults,
                "provider": provider,
                "explicit_headers": explicit_headers,
            })
        oidc_context = None
        ad_responses_context = None
        raw_key_context = None
        raw_auth_context = None
        try:
            # A tokenless context must not match an unrelated nested None token.
            oidc_context = _azure_oidc_request.set(None)
            ad_responses_context = _azure_ad_responses_request.set(None)
            raw_key_provider = None
            if provider == "azure_ai" and companion_auth and _raw_api_key_guard:
                _install_raw_api_key_guard_override_bridge(transport)
                raw_key_provider = transport
            if _raw_api_key_guard and any(
                name.lower() == "authorization" for name in (kwargs.get("headers") or {})
            ):
                _install_raw_api_key_guard_bridge()
                _install_raw_api_key_guard_override_bridge(transport)
                raw_key_provider = transport
                snapshot = getattr(self, "_raw_guard_auth_snapshot", {})
                if (
                    kwargs.get("api_key") == DUMMY_LITELLM_API_KEY
                    and not snapshot.get("generic_key", True)
                    and JSONProviderRegistry.supports_responses_api(transport)
                    and _uses_openai_responses_transport(transport_model, transport)
                ):
                    headers = dict(kwargs["headers"])
                    authorization = [name for name in headers if name.lower() == "authorization"]
                    if len(authorization) == 1:
                        # Native JSON Responses merges explicit headers after
                        # creating its guard header, using case-sensitive keys.
                        headers["Authorization"] = headers.pop(authorization[0])
                        kwargs["headers"] = headers
            # A nested non-guard call must not inherit an outer guard's provenance.
            raw_key_context = _raw_api_key_guard_provider.set(raw_key_provider)
            raw_auth_context = _raw_api_key_guard_auth.set(
                getattr(self, "_raw_guard_auth_snapshot", None) if raw_key_provider else None
            )
            if (
                provider == "azure" and (azure_ad_token or companion_auth) and not oidc_selector
                and _uses_openai_responses_transport(transport_model, transport)
            ) or (provider == "azure_ai" and companion_auth):
                _install_azure_oidc_bridge()
                environment = dict(self._azure_oidc_environment)
                _azure_ad_responses_request.set({
                    "dispatch_token": azure_ad_token,
                    "generated_guard": _azure_ad_guard or (provider == "azure_ai" and _raw_api_key_guard),
                    "companion": companion_auth,
                    "environment": environment,
                    "auth_environment": {**environment, **self._azure_oidc_auth_environment},
                    "selector_hash": hashlib.sha256(azure_ad_token.encode()).hexdigest()
                    if isinstance(azure_ad_token, str) else None,
                    "identity_hash": hashlib.sha256(
                        json.dumps(
                            {**environment, **self._azure_oidc_auth_environment}, sort_keys=True
                        ).encode()
                    ).hexdigest(),
                })
            if provider == "azure" and (oidc_selector or ordinary_sdk_auth):
                _install_azure_oidc_bridge()
                environment = dict(self._azure_oidc_environment)
                if set(environment) != set(AZURE_OIDC_ENV_VARS):
                    raise RuntimeError("Azure OIDC exchange snapshot is incomplete")
                auth_environment = {**environment, **self._azure_oidc_auth_environment}
                # A missing selector scopes ordinary AD to SDK identity/cache
                # handling without entering the OIDC exchange or resolver.
                _azure_oidc_request.set({
                    "selector": oidc_selector,
                    "dispatch_token": azure_ad_token,
                    "generated_guard": _azure_oidc_guard or _azure_ad_guard,
                    "environment": environment,
                    "auth_environment": auth_environment,
                    "selector_hash": hashlib.sha256(azure_ad_token.encode()).hexdigest()
                    if isinstance(azure_ad_token, str) else None,
                    "identity_hash": hashlib.sha256(json.dumps(auth_environment, sort_keys=True).encode()).hexdigest(),
                })
            if provider != "bedrock_mantle":
                return await _completion(**kwargs)
            request_credentials = {
                key: kwargs[key]
                for key in BEDROCK_MANTLE_REQUEST_CONTEXT_KEYS
                if key in kwargs
            }
            guard_generic_api_key = kwargs.get("api_key") == DUMMY_LITELLM_API_KEY
            if not request_credentials and not guard_generic_api_key:
                return await _completion(**kwargs)
            if BedrockMantleAuthMixin is None:
                raise RuntimeError("The installed LiteLLM version does not provide the Bedrock Mantle signer bridge")
            # LiteLLM stores aws_* completion kwargs in litellm_params, while the
            # Bedrock Mantle signer only receives optional_params. Install the bridge
            # only when this provider is used, then scope credentials to this task.
            _install_bedrock_mantle_signer_bridge()
            credentials_token = _bedrock_mantle_request_credentials.set(request_credentials)
            block_bearer_token = _bedrock_mantle_block_bearer.set(guard_generic_api_key)
            try:
                return await _completion(**kwargs)
            finally:
                _bedrock_mantle_block_bearer.reset(block_bearer_token)
                _bedrock_mantle_request_credentials.reset(credentials_token)
        finally:
            if raw_auth_context is not None:
                _raw_api_key_guard_auth.reset(raw_auth_context)
            if raw_key_context is not None:
                _raw_api_key_guard_provider.reset(raw_key_context)
            if ad_responses_context is not None:
                _azure_ad_responses_request.reset(ad_responses_context)
            if oidc_context is not None:
                _azure_oidc_request.reset(oidc_context)
            if sdk_token is not None:
                _sdk_request_headers.reset(sdk_token)
            if databricks_token is not None:
                _databricks_request_keyless.reset(databricks_token)
            if vertex_default_token is not None:
                _vertex_request_default_adc.reset(vertex_default_token)
            if vertex_aws_token is not None:
                _vertex_request_aws_environment.reset(vertex_aws_token)
            if vertex_active_token is not None:
                _vertex_request_active.reset(vertex_active_token)
            if vertex_token is not None:
                _vertex_request_credentials.reset(vertex_token)
            if anthropic_token is not None:
                _anthropic_request_auth_token.reset(anthropic_token)

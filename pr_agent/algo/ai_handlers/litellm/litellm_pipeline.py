"""Chat-completion pipeline: retry wrapper, request kwargs and callback context.

Split out of ``litellm_ai_handler`` (R1.2c) to keep every module within the
800-line module invariant. ``chat_completion``, ``_chat_completion_with_retry``,
``add_litellm_callbacks``, ``_get_request_user_field``, ``prepare_logs`` and
``_capture_log_context`` are moved verbatim into ``PipelineMixin``.
"""

import json
import os

import httpx
import litellm
import openai
from tenacity import retry, retry_if_exception, stop_after_attempt

from pr_agent.algo import (
    GPT6_MODELS_WITHOUT_NONE_EFFORT,
    GPT6_SOL_TIER_MODELS,
)
from pr_agent.algo.ai_handlers.cloud_auth import (
    AWS_REQUEST_CREDENTIAL_KEYS,
    _get_bedrock_model_region,
)
from pr_agent.algo.ai_handlers.litellm.litellm_aws import AWS_PROVIDER_CALL_FALLBACK_MESSAGE
from pr_agent.algo.ai_handlers.litellm.litellm_messages import _as_bool
from pr_agent.algo.ai_handlers.litellm.litellm_request import _strip_openai_azure_prefixes
from pr_agent.algo.ai_handlers.litellm_helpers import (
    EmptyTruncatedResponseError,
    _process_litellm_extra_body,
)
from pr_agent.algo.run_output import get_version
from pr_agent.algo.utils import ReasoningEffort
from pr_agent.config_loader import get_settings, get_verbosity_level
from pr_agent.log import get_logger

MODEL_RETRIES = 2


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


class PipelineMixin:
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
                PipelineMixin._model_cost_entry_supports_reasoning(candidate)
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

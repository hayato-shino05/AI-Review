"""Low-level completion dispatch, request-isolation bridges and completion bookkeeping.

Split out of ``litellm_ai_handler`` (R1.2c) to keep every module within the
800-line module invariant. ``_get_completion``, ``_acompletion``,
``probe_completion`` and the usage/cost helpers are moved verbatim into
``CompletionMixin``.
"""

import asyncio
import hashlib
import json

import httpx
import litellm
import openai
from litellm import acompletion

from pr_agent.algo import normalize_litellm_model
from pr_agent.algo.run_details import _as_decimal_cost, record_ai_call
from pr_agent.algo.ai_handlers.cloud_auth import (
    AZURE_OIDC_ENV_VARS,
    BEDROCK_MANTLE_REQUEST_CONTEXT_KEYS,
    DUMMY_LITELLM_API_KEY,
    BedrockMantleAuthMixin,
    _anthropic_request_auth_token,
    _azure_ad_responses_request,
    _azure_ai_native_transport,
    _azure_oidc_request,
    _bedrock_mantle_block_bearer,
    _bedrock_mantle_request_credentials,
    _check_sdk_marker_collision,
    _databricks_request_keyless,
    _exchange_azure_oidc_token,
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
    _merge_sdk_headers,
    _raw_api_key_guard_auth,
    _raw_api_key_guard_provider,
    _request_local_openai_headers,
    _resolve_provider_registry,
    _sdk_request_headers,
    _uses_openai_responses_transport,
    _vertex_request_active,
    _vertex_request_aws_environment,
    _vertex_request_credentials,
    _vertex_request_default_adc,
)
from pr_agent.algo.ai_handlers.litellm_helpers import (
    EmptyTruncatedResponseError,
    _close_stream,
    _handle_streaming_response,
    _response_field,
)
from pr_agent.config_loader import get_settings
from pr_agent.log import get_logger


class CompletionMixin:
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
                cost_usd = CompletionMixin._read_positive_response_cost(response, usage)
                if cost_usd is None and model and CompletionMixin._has_priceable_usage(usage):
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
                    and _resolve_provider_registry().supports_responses_api(transport)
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

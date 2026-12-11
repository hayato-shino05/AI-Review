"""Message building, reasoning controls, token budgets and prompt-cache helpers.

Split out of ``litellm_request`` (R1.2b) to keep every module within the
800-line module invariant. Methods are moved verbatim into ``MessagesMixin``;
``RequestMixin`` in ``litellm_request`` inherits it.
"""

import json
import os
import re

import litellm

from pr_agent.algo import (
    GPT6_MODELS,
    GPT6_MODELS_WITHOUT_NONE_EFFORT,
    GPT6_OPENROUTER_ROUTING_SUFFIXES,
    GROK_REASONING_EFFORT_LEVELS,
)
from pr_agent.algo.prompt_fragments import render_skills_prefix
from pr_agent.algo.skills_loader import get_skills_context
from pr_agent.algo.utils import ReasoningEffort
from pr_agent.config_loader import get_settings, get_verbosity_level
from pr_agent.log import get_logger

# Lowest config.max_output_tokens honored; Bedrock Claude with thinking needs this much to answer.
MIN_MAX_OUTPUT_TOKENS = 4096

# Token-count allowances used when estimating the cached prompt prefix for the
# cache_control_injection_points pre-call warning. Mirrors pr_help_message.py.
_CACHE_MESSAGE_FRAMING_ALLOWANCE = 16

_CACHE_REPLY_FRAMING_ALLOWANCE = 16

# Providers that serve Anthropic Claude models and honor cache_control injection.
_ANTHROPIC_CACHE_REQUEST_PROVIDERS = ("anthropic", "bedrock", "bedrock_mantle", "vertex_ai")

# One-time warnings telling the operator when an enabled prompt-cache config cannot take
# effect, keyed by (model, reason) so the same warning is logged once per process. See
# _warn_prompt_cache_conditions.
_ANTHROPIC_CACHE_WARNING_LOG: set[tuple[str, str]] = set()


def _as_bool(value, default: bool) -> bool:
    """Parse a config value that may arrive as a bool (toml) or a string (env override)."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes", "on")
    return default


def _as_list(value) -> list:
    """Parse a config value that may arrive as an list[str] (toml) or a string (env override)."""
    if isinstance(value, (list, tuple)):
        return [str(v).strip() for v in value if str(v).strip()]
    if isinstance(value, str):
        return [v.strip() for v in value.split(",") if v.strip()]
    return []


def _log_anthropic_cache_warning(model: str, reason: str) -> None:
    """Log one warning per process for a prompt-cache config that cannot take effect."""
    key = (model, reason)
    if key in _ANTHROPIC_CACHE_WARNING_LOG:
        return
    _ANTHROPIC_CACHE_WARNING_LOG.add(key)
    get_logger().warning(
        f"cache_control_injection_points may not take effect for {model}: {reason}"
    )


class MessagesMixin:
    @staticmethod
    def _litellm_supports_temperature(
        model: str,
        custom_llm_provider: str | None = None,
    ) -> bool:
        """Probe litellm's parameter metadata for temperature support.

        The list returned by ``litellm.get_supported_openai_params`` is the
        provider's canonical parameters, so temperature disappears for providers
        that reject it. Like ``_litellm_supports_reasoning``, the lookup is
        exact per spelling, so every suffix of the id is probed after stripping
        the leading ``openrouter/`` segment, plus the ``xai/``-prefixed bare
        name, to mirror the old ``endswith("/<id>")`` membership. The caller
        passes the api-key-guard-resolved provider when it has one, which skips
        the probe's own bare-model resolution inside ``get_supported_openai_params``
        (openai-compatible providers still map through their own config, but that
        internal step never touches the snapshotted api key). Models litellm
        does not know raise and are treated as not supporting temperature: the
        same safe default as the reasoning gate, so an unknown endpoint never
        receives a parameter that might be rejected.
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
        probe_failure = None
        for candidate in candidates:
            try:
                supported_params = litellm.get_supported_openai_params(
                    model=candidate,
                    custom_llm_provider=custom_llm_provider or None,
                ) or []
            except Exception as e:
                if probe_failure is None:
                    probe_failure = e
                continue
            if "temperature" in supported_params:
                return True
        if probe_failure is not None:
            get_logger().warning(
                f"Failed to probe litellm temperature metadata for {model}: {probe_failure}"
            )
        return False

    @staticmethod
    def _is_claude_family_model(model: str) -> bool:
        """Recognize Claude model ids through any provider prefix.

        Claude reasoning is configured only through the dedicated extended/adaptive
        thinking settings, so the generic reasoning_effort path must not pick these
        models up even though litellm marks claude-sonnet-4-5 and claude-haiku-4-5
        as reasoning-capable: litellm maps reasoning_effort to a thinking token
        budget there, silently enabling thinking for a model not opted in.
        """
        normalized = model.lower().replace("_", "-").replace(".", "-")
        return re.search(r"claude(?:-|$)", normalized) is not None

    @staticmethod
    def _uses_gemini_low_reasoning_floor(model: str) -> bool:
        """Return whether Gemini reasoning needs a supported-level floor."""
        normalized_model = model.rsplit(":", 1)[0] if model.startswith("openrouter/") else model
        return any(
            normalized_model == gemini_id or normalized_model.endswith("/" + gemini_id)
            for gemini_id in ("gemini-3.7-flash", "gemini-3.8-flash")
        )

    @classmethod
    def _clamp_gemini_reasoning_effort(cls, model: str, reasoning_effort: str) -> str:
        """Map unsupported Gemini 3.x ``minimal`` effort to the nearest level."""
        if cls._uses_gemini_low_reasoning_floor(model) and reasoning_effort == "minimal":
            return "low"
        return reasoning_effort

    @staticmethod
    def _grok_reasoning_levels_for(model: str) -> set[str] | None:
        """Return the reasoning-effort levels accepted by a registered Grok model."""
        normalized_model = model.rsplit(":", 1)[0] if model.startswith("openrouter/") else model
        return next(
            (
                levels
                for grok_id, levels in GROK_REASONING_EFFORT_LEVELS.items()
                if normalized_model == grok_id or normalized_model.endswith("/" + grok_id)
            ),
            None,
        )

    @classmethod
    def _clamp_openrouter_reasoning_effort(
        cls, model: str, reasoning_effort: str, reasoning_max_tokens: int = 0
    ) -> str:
        """Apply every OpenRouter-side reasoning-effort clamp and return the level requested.

        Both the request builder and get_output_token_reserve route through this, so a clamp
        added for one model family cannot be missing from the output-token reserve and leave
        it disagreeing with the reasoning object actually sent.
        """
        if not reasoning_effort:
            return reasoning_effort

        if reasoning_effort == ReasoningEffort.MINIMAL.value and reasoning_max_tokens <= 0:
            # Every GPT-6 model page omits "minimal", so PR-Agent corrects an explicit
            # "minimal" to "low". A positive budget still takes precedence below, which is why
            # this is skipped when one is configured.
            gpt6_model = model.removeprefix("openrouter/")
            if gpt6_model.endswith(GPT6_OPENROUTER_ROUTING_SUFFIXES):
                gpt6_model = gpt6_model.rsplit(":", 1)[0]
            if cls._gpt6_model_name(gpt6_model) in GPT6_MODELS:
                get_logger().info(
                    f"{model} does not support reasoning_effort='minimal'; using 'low' instead."
                )
                reasoning_effort = ReasoningEffort.LOW.value

        if reasoning_effort == ReasoningEffort.NONE.value:
            # The pages of GPT6_MODELS_WITHOUT_NONE_EFFORT members omit "none", so PR-Agent
            # corrects an explicit "none" to "low". That branch would otherwise be reached
            # ahead of the token budget and win, discarding the budget, so correcting the value
            # is what lets a configured budget apply. Clamp regardless of budget.
            gpt6_model = model.removeprefix("openrouter/")
            if gpt6_model.endswith(GPT6_OPENROUTER_ROUTING_SUFFIXES):
                gpt6_model = gpt6_model.rsplit(":", 1)[0]
            if cls._gpt6_model_name(gpt6_model) in GPT6_MODELS_WITHOUT_NONE_EFFORT:
                get_logger().info(
                    f"{model} does not support reasoning_effort='none'; using 'low' instead."
                )
                reasoning_effort = ReasoningEffort.LOW.value

        clamped_effort = cls._clamp_grok_reasoning_effort(model, reasoning_effort)
        if clamped_effort != reasoning_effort:
            get_logger().info(
                f"Grok model {model} does not support reasoning_effort="
                f"'{reasoning_effort}'; using '{clamped_effort}' instead."
            )
            reasoning_effort = clamped_effort

        if reasoning_effort == "none" and cls._uses_gemini_low_reasoning_floor(model):
            get_logger().info(f"Gemini model {model} does not support reasoning_effort='none'; using 'low' instead.")
            reasoning_effort = "low"
        return reasoning_effort

    @classmethod
    def _clamp_grok_reasoning_effort(cls, model: str, reasoning_effort: str) -> str:
        """Clamp a configured reasoning effort to the closest supported Grok level."""
        grok_levels = cls._grok_reasoning_levels_for(model)
        if not grok_levels or reasoning_effort in grok_levels:
            return reasoning_effort
        try:
            ReasoningEffort(reasoning_effort)
        except (ValueError, TypeError):
            return reasoning_effort
        if reasoning_effort in ("max", "xhigh"):
            return "xhigh" if "xhigh" in grok_levels else "high"
        return "low"

    @staticmethod
    def _validate_reasoning_effort(configured_effort) -> str:
        """Normalize a configured reasoning effort, falling back to MEDIUM for an unknown level."""
        try:
            ReasoningEffort(configured_effort)
            return configured_effort
        except (ValueError, TypeError):
            reasoning_effort = ReasoningEffort.MEDIUM.value
            if configured_effort is not None:
                get_logger().warning(
                    f"Invalid reasoning_effort '{configured_effort}' in config. "
                    f"Using default '{reasoning_effort}'. Valid values: {[e.value for e in ReasoningEffort]}"
                )
            return reasoning_effort

    def _resolve_reasoning_effort(self, model: str, configured_effort) -> str:
        """Validate a configured reasoning effort and clamp it to this model's Grok levels."""
        reasoning_effort = self._validate_reasoning_effort(configured_effort)
        clamped_effort = self._clamp_grok_reasoning_effort(model, reasoning_effort)
        clamped_effort = self._clamp_gemini_reasoning_effort(model, clamped_effort)
        if clamped_effort != reasoning_effort:
            get_logger().info(
                f"Model {model} does not support reasoning_effort='{reasoning_effort}'; "
                f"using '{clamped_effort}' instead."
            )
        return clamped_effort

    def _apply_openrouter_request_controls(
        self,
        model: str,
        kwargs: dict,
        inherited_reasoning_effort: str | None = None,
    ) -> dict:
        """Apply handler-local OpenRouter routing, reasoning, and output controls."""
        openrouter_settings = self._openrouter_controls
        extra_body = kwargs.get("extra_body")
        if not isinstance(extra_body, dict):
            if extra_body:
                get_logger().warning(
                    "Ignoring non-dict litellm extra_body; applying OpenRouter controls to a fresh dict."
                )
            extra_body = {}
        provider_cfg = extra_body.get("provider")
        if provider_cfg is not None and not isinstance(provider_cfg, dict):
            get_logger().warning(
                "Ignoring non-dict extra_body.provider; OpenRouter controls will replace it."
            )
            provider_cfg = None
        if provider_cfg is None:
            provider_cfg = {}
            extra_body["provider"] = provider_cfg

        # Normalize operator-controlled config: Dynaconf/env overrides can
        # arrive as strings (AUTO_CAST_FOR_DYNACONF is disabled), so coerce
        # defensively instead of trusting the declared types.
        provider_only = _as_list(openrouter_settings.get("provider_only", []))
        provider_order = _as_list(openrouter_settings.get("provider_order", []))
        if provider_only:
            provider_cfg["only"] = provider_only
        elif provider_order:
            provider_cfg["order"] = provider_order
            provider_cfg["allow_fallbacks"] = _as_bool(openrouter_settings.get("allow_fallbacks", True), default=True)

        # OpenRouter data-collection policy is opt-in: :free endpoints require
        # the account's "free model training" allowance, so injecting "deny"
        # makes every free model unreachable (404 no endpoints). Only send the
        # field when SHINO_OPENROUTER_DATA_COLLECTION=allow|deny is explicit;
        # an explicit extra_body provider.data_collection always wins.
        data_collection = os.environ.get("SHINO_OPENROUTER_DATA_COLLECTION", "").strip().lower()
        if data_collection:
            if data_collection not in ("deny", "allow"):
                get_logger().warning(
                    f"Ignoring invalid SHINO_OPENROUTER_DATA_COLLECTION '{data_collection}'."
                )
            else:
                provider_cfg.setdefault("data_collection", data_collection)

        reasoning = {}
        effective_reasoning_effort = str(
            openrouter_settings.get("reasoning_effort", "") or ""
        ).strip().lower()
        reasoning_max_tokens = self._coerce_token_value(openrouter_settings.get("reasoning_max_tokens", 0))
        if effective_reasoning_effort:
            try:
                ReasoningEffort(effective_reasoning_effort)
            except (TypeError, ValueError):
                get_logger().warning(
                    f"Ignoring invalid openrouter.reasoning_effort '{effective_reasoning_effort}'. "
                    f"Valid values: {[effort.value for effort in ReasoningEffort]}."
                )
                effective_reasoning_effort = ""
        if not effective_reasoning_effort:
            if reasoning_max_tokens > 0 and inherited_reasoning_effort:
                if inherited_reasoning_effort == "none":
                    get_logger().warning(
                        f"Ignoring config.reasoning_effort='{inherited_reasoning_effort}' because "
                        "openrouter.reasoning_max_tokens takes precedence."
                    )
                else:
                    get_logger().info(
                        "Using openrouter.reasoning_max_tokens over"
                        f" config.reasoning_effort='{inherited_reasoning_effort}'."
                    )
            elif reasoning_max_tokens <= 0:
                effective_reasoning_effort = inherited_reasoning_effort or ""

        if effective_reasoning_effort:
            effective_reasoning_effort = self._clamp_openrouter_reasoning_effort(
                model, effective_reasoning_effort, reasoning_max_tokens
            )

        # Preserve explicit disablement; otherwise keep effort and max_tokens
        # mutually exclusive by preferring the token budget.
        if effective_reasoning_effort == "none":
            if reasoning_max_tokens > 0:
                get_logger().warning(
                    "Ignoring openrouter.reasoning_max_tokens because "
                    "openrouter.reasoning_effort='none' disables reasoning."
                )
            reasoning["enabled"] = False
        elif reasoning_max_tokens > 0:
            if effective_reasoning_effort:
                get_logger().warning(
                    f"Ignoring openrouter.reasoning_effort='{effective_reasoning_effort}' because "
                    "openrouter.reasoning_max_tokens takes precedence."
                )
            reasoning["max_tokens"] = reasoning_max_tokens
        elif effective_reasoning_effort:
            # OpenRouter uses xhigh for the max alias; extra_body bypasses
            # LiteLLM's OpenRouter parameter mapping.
            reasoning["effort"] = "xhigh" if effective_reasoning_effort == "max" else effective_reasoning_effort
        if reasoning:
            get_logger().info(f"Adding OpenRouter reasoning {reasoning} to model {model}.")
            extra_body["reasoning"] = reasoning

        if extra_body:
            kwargs["extra_body"] = extra_body

        max_tokens = self._coerce_token_value(openrouter_settings.get("max_tokens", 0))
        output_limit_param = (
            "max_completion_tokens" if "max_completion_tokens" in kwargs else "max_tokens"
        )
        if max_tokens > 0:
            existing = self._coerce_token_value(kwargs.get(output_limit_param, 0))
            kwargs[output_limit_param] = min(existing, max_tokens) if existing > 0 else max_tokens
        effective_max_tokens = self._coerce_token_value(kwargs.get(output_limit_param, 0))
        effective_reasoning_max_tokens = self._coerce_token_value(reasoning.get("max_tokens", 0))
        effective_reasoning_effort = reasoning.get("effort")
        if (
            model.startswith("openrouter/anthropic/")
            and 0 < effective_max_tokens
            and (
                0 < effective_reasoning_max_tokens >= effective_max_tokens
                or (effective_reasoning_effort and effective_max_tokens <= 1024)
            )
        ):
            minimum_reasoning_tokens = effective_reasoning_max_tokens or 1024
            get_logger().warning(
                f"OpenRouter Anthropic max_tokens ({effective_max_tokens}) must be greater than "
                f"the reasoning budget ({minimum_reasoning_tokens}) to leave output headroom."
            )
        return kwargs

    @staticmethod
    def _coerce_token_value(value) -> int:
        """Mirror the request's permissive integer coercion without conversion failures."""
        try:
            return int(value)
        except (TypeError, ValueError, OverflowError):
            return 0

    def _claude_thinking_mode(self, model: str) -> str | None:
        """Return the thinking mode selected by request construction for this model."""
        adaptive_model = self._model_uses_adaptive_thinking(model)
        if adaptive_model and self._claude_thinking_controls["enable_claude_adaptive_thinking"]:
            return "adaptive"
        if (
            model in self.claude_extended_thinking_models
            and self._claude_thinking_controls["enable_claude_extended_thinking"]
        ):
            return "unsupported_extended" if adaptive_model else "extended"
        return None

    def _get_claude_extended_thinking_limits(self) -> tuple[int, int]:
        """Validate and return the snapshotted extended-thinking budget and output cap."""
        extended_thinking_budget_tokens = self._claude_thinking_controls["extended_thinking_budget_tokens"]
        extended_thinking_max_output_tokens = self._claude_thinking_controls["extended_thinking_max_output_tokens"]

        if not isinstance(extended_thinking_budget_tokens, int) or extended_thinking_budget_tokens <= 0:
            raise ValueError(
                f"extended_thinking_budget_tokens must be a positive integer, "
                f"got {extended_thinking_budget_tokens}"
            )
        if not isinstance(extended_thinking_max_output_tokens, int) or extended_thinking_max_output_tokens <= 0:
            raise ValueError(
                f"extended_thinking_max_output_tokens must be a positive integer, "
                f"got {extended_thinking_max_output_tokens}"
            )
        if extended_thinking_max_output_tokens < extended_thinking_budget_tokens:
            raise ValueError(
                f"extended_thinking_max_output_tokens ({extended_thinking_max_output_tokens}) must be greater than "
                f"or equal to extended_thinking_budget_tokens ({extended_thinking_budget_tokens})"
            )
        return extended_thinking_budget_tokens, extended_thinking_max_output_tokens

    @classmethod
    def _configured_max_output_tokens(cls) -> int:
        """Return config.max_output_tokens, warning about values that would unset or undercut the cap."""
        value = get_settings().config.get("max_output_tokens", 0)
        output_tokens = cls._coerce_token_value(value)
        if value is None or value is False or value == 0 or str(value).strip() in ("", "0"):
            return 0
        if output_tokens == 0:
            get_logger().warning(f"Ignoring invalid config.max_output_tokens: {value!r}")
            return 0
        if output_tokens < 0:
            get_logger().warning(f"Ignoring negative config.max_output_tokens: {output_tokens}")
            return 0
        if output_tokens < MIN_MAX_OUTPUT_TOKENS:
            get_logger().warning(
                f"Raising config.max_output_tokens from {output_tokens} to {MIN_MAX_OUTPUT_TOKENS}: "
                f"smaller caps can leave no room for the answer when reasoning is enabled"
            )
            return MIN_MAX_OUTPUT_TOKENS
        return output_tokens

    def _resolve_output_token_limit(self, model: str, openrouter_model: str | None) -> int:
        """Return the final positive output cap selected by PR-Agent request controls."""
        if self._claude_thinking_mode(model) == "extended":
            _, output_tokens = self._get_claude_extended_thinking_limits()
        else:
            output_tokens = self._configured_max_output_tokens()

        if openrouter_model:
            openrouter_output_tokens = self._coerce_token_value(self._openrouter_controls.get("max_tokens", 0))
            if openrouter_output_tokens > 0:
                output_tokens = (
                    min(output_tokens, openrouter_output_tokens)
                    if output_tokens > 0
                    else openrouter_output_tokens
                )
        return max(0, output_tokens)

    def get_output_token_limit(self, model: str) -> int:
        """Return the output cap that this handler will request for the supplied model."""
        custom_llm_provider = self._custom_llm_provider
        configured_deployment_id = self.deployment_id
        routed_model = self._route_model_for_request(model, custom_llm_provider, configured_deployment_id)
        completion_model = self._normalize_gpt5_model_for_request(routed_model, model, custom_llm_provider)
        request_provider = self._resolve_configured_request_provider(routed_model, custom_llm_provider)
        openrouter_model = self._canonical_openrouter_model(completion_model, request_provider)
        return self._resolve_output_token_limit(completion_model, openrouter_model)

    def get_output_token_reserve(self, model: str, default_output_tokens: int) -> int:
        """Return completion headroom to reserve while fitting a request prompt."""
        output_tokens = self.get_output_token_limit(model)
        if output_tokens > 0:
            return output_tokens

        default_output_tokens = self._coerce_token_value(default_output_tokens)
        custom_llm_provider = self._custom_llm_provider
        routed_model = self._route_model_for_request(model, custom_llm_provider, self.deployment_id)
        request_provider = self._resolve_configured_request_provider(routed_model, custom_llm_provider)
        openrouter_model = self._canonical_openrouter_model(
            routed_model, request_provider
        )
        if not openrouter_model:
            return default_output_tokens

        reasoning_tokens = self._coerce_token_value(
            self._openrouter_controls.get("reasoning_max_tokens", 0)
        )
        # Route through the same clamp the request builder uses: if that request will send a
        # reasoning token budget, this reserve has to account for it.
        reasoning_effort = self._clamp_openrouter_reasoning_effort(
            openrouter_model,
            str(self._openrouter_controls.get("reasoning_effort", "") or "").strip().lower(),
            reasoning_tokens,
        )
        if reasoning_effort == "none" or reasoning_tokens <= 0:
            return default_output_tokens
        return default_output_tokens + reasoning_tokens

    @staticmethod
    def normalize_request_prompts(model: str, system_prompt: str, user_prompt: str) -> tuple[str, str]:
        """Return the prompt strings that request construction will send."""
        if 'claude' in model and not system_prompt:
            system_prompt = "No system prompt provided"
        return system_prompt, user_prompt

    def build_request_messages(
        self,
        model: str,
        system_prompt: str,
        user_prompt: str,
        *,
        image_path: str | None = None,
    ) -> list[dict]:
        """Build the exact message payload for normalized prompt strings."""
        combine_prompts = (
            self._uses_user_message_only(model)
            or get_settings().config.custom_reasoning_model
        )
        if combine_prompts:
            user_prompt = f"{system_prompt}\n\n\n{user_prompt}"
            content = user_prompt
            if image_path:
                content = [
                    {"type": "text", "text": user_prompt},
                    {"type": "image_url", "image_url": {"url": image_path}},
                ]
            return [{"role": "user", "content": content}]

        user_content = user_prompt
        if image_path:
            user_content = [
                {"type": "text", "text": user_prompt},
                {"type": "image_url", "image_url": {"url": image_path}},
            ]
        return [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ]

    def _uses_user_message_only(self, model: str) -> bool:
        """Recognize user-only models through any routed provider prefix."""
        return any(
            model == registered_model or model.endswith(f"/{registered_model}")
            for registered_model in self.user_message_only_models
        )

    def _configure_claude_extended_thinking(self, model: str, kwargs: dict) -> dict:
        """
        Configure Claude extended thinking parameters if applicable.

        Args:
            model (str): The AI model being used
            kwargs (dict): The keyword arguments for the model call

        Returns:
            dict: Updated kwargs with extended thinking configuration
        """
        extended_thinking_budget_tokens, extended_thinking_max_output_tokens = (
            self._get_claude_extended_thinking_limits()
        )

        kwargs["thinking"] = {
            "type": "enabled",
            "budget_tokens": extended_thinking_budget_tokens
        }
        if get_verbosity_level() >= 2:
            get_logger().info(
                f"Adding max output tokens {extended_thinking_max_output_tokens} to model {model}, "
                f"extended thinking budget tokens: {extended_thinking_budget_tokens}"
            )
        kwargs["max_tokens"] = extended_thinking_max_output_tokens

        # temperature may only be set to 1 when thinking is enabled
        if get_verbosity_level() >= 2:
            get_logger().info("Temperature may only be set to 1 when thinking is enabled with claude models.")
        kwargs["temperature"] = 1

        return kwargs

    @staticmethod
    def _validated_model_name_list(setting_name: str, settings=None) -> list[str]:
        """Return a stripped config list of model names, or an empty list when malformed."""
        value = (settings or get_settings()).config.get(setting_name, []) or []
        if not value:
            return []
        if not isinstance(value, list) or not all(
            isinstance(model, str) and model.strip() for model in value
        ):
            get_logger().warning(
                f"Invalid {setting_name} in config; expected a list of model name strings. "
                "Ignoring it and using the built-in Claude thinking model detection."
            )
            return []
        return [model.strip() for model in value]

    @staticmethod
    def _is_claude_adaptive_thinking_model(model: str) -> bool:
        """Return whether a Claude model requires the adaptive thinking API."""
        normalized_model = model.lower().replace("_", "-").replace(".", "-")
        return re.search(
            r"claude-(?:opus-4-(?:7|8)|(?:opus|sonnet|fable)-5)(?:[^0-9]|$)",
            normalized_model,
        ) is not None

    def _model_uses_adaptive_thinking(self, model: str) -> bool:
        """Return whether a model should receive the adaptive-thinking payload."""
        return (
            isinstance(model, str)
            and model.strip() in self.claude_adaptive_thinking_models_override
        ) or self._is_claude_adaptive_thinking_model(model)

    def _is_claude_model(self, model: str) -> bool:
        """Treat models listed in a Claude thinking override as Claude, for opaque Bedrock ARNs."""
        return isinstance(model, str) and (
            "claude" in model.lower()
            or model.strip() in self.claude_adaptive_thinking_models_override
            or model.strip() in self.claude_extended_thinking_models
        )

    def _configure_claude_adaptive_thinking(self, model: str, kwargs: dict) -> dict:
        """Configure thinking for Claude models that reject token budgets."""
        kwargs["thinking"] = {"type": "adaptive"}
        effort = self._default_reasoning_effort
        if effort in ("low", "medium", "high", "xhigh", "max"):
            kwargs["output_config"] = {"effort": effort}
        get_logger().info(
            f"Using adaptive thinking for model {model}"
            + (f" with output_config effort '{effort}'" if "output_config" in kwargs else "")
        )
        # Adaptive-thinking Claude models have sampling parameters removed, so
        # never send temperature here. This pop is load-bearing rather than
        # defensive: litellm's parameter metadata still reports temperature for
        # these ids, so it would otherwise reach the model. It carries
        # bedrock/anthropic.claude-opus-4-7-v1:0 and
        # bedrock/us.anthropic.claude-opus-4-7 without the two combined, so for
        # bedrock/us.anthropic.claude-opus-4-7-v1:0 this line is the only thing
        # stopping a temperature reaching the model.
        kwargs.pop("temperature", None)
        return kwargs

    @staticmethod
    def _resolve_cache_control_injection_points():
        """Read and validate LITELLM.CACHE_CONTROL_INJECTION_POINTS for Anthropic prompt caching
        via LiteLLM (https://docs.litellm.ai/docs/tutorials/prompt_caching).

        Accepts a native TOML array in the [litellm] section of configuration.toml / .pr_agent.toml,
        e.g. ``cache_control_injection_points = [{location = "message", role = "system"}]``; a
        JSON-string form is also accepted so the value can be supplied via an environment-variable
        override. Returns the parsed list, or None when unset/disabled. Raises ValueError on a
        malformed value so the caller can surface it as a configuration error rather than retrying it.
        """
        cache_control_injection_points = get_settings().get("LITELLM.CACHE_CONTROL_INJECTION_POINTS", None)
        # Only genuinely unset/disabled values short-circuit. Other falsy-but-malformed values
        # (e.g. 0, False, {}) fall through to type validation below and raise ValueError.
        if cache_control_injection_points in (None, "", []):
            return None
        if isinstance(cache_control_injection_points, str):
            try:
                cache_control_injection_points = json.loads(cache_control_injection_points)
            except json.JSONDecodeError as e:
                raise ValueError(f"LITELLM.CACHE_CONTROL_INJECTION_POINTS contains invalid JSON: {str(e)}") from e
        if not isinstance(cache_control_injection_points, list):
            raise ValueError("LITELLM.CACHE_CONTROL_INJECTION_POINTS must be a JSON/TOML array")
        return cache_control_injection_points

    def _split_system_prompt_for_skills_cache(self, messages: list[dict], model: str, injection_points) -> None:
        """Add a cache breakpoint at the end of the shared skills prefix (#4007).

        The review tools open their system prompts with an identical skills block, so marking
        that block lets Anthropic read one cache entry across /review, /describe and /improve
        instead of writing one per tool. The tool-specific remainder keeps its own breakpoint
        rather than losing it, so a tool that repeats still reads its whole system prompt; the
        price is a second breakpoint slot of the four Anthropic allows, not a smaller cache.
        Only applies to Anthropic Claude models when a configured injection point targets the
        system message and the rendered prefix matches; every other request keeps the plain
        system string. Splitting at the prefix is safe because the two text blocks concatenate
        back to the original content.
        """
        if not injection_points or not self._is_claude_model(model):
            return
        system_point = next(
            (point for point in injection_points if isinstance(point, dict) and point.get("role") == "system"),
            None,
        )
        if system_point is None:
            return
        system_index = next(
            (index for index, message in enumerate(messages) if message.get("role") == "system"),
            None,
        )
        if system_index is None:
            return
        content = messages[system_index].get("content")
        if not isinstance(content, str):
            return
        prefix = render_skills_prefix(skills_context=get_skills_context())
        if not prefix or not content.startswith(prefix):
            return
        control = system_point.get("control") or {"type": "ephemeral"}
        messages[system_index]["content"] = [
            {"type": "text", "text": prefix, "cache_control": control},
            {"type": "text", "text": content[len(prefix):], "cache_control": control},
        ]

    @staticmethod
    def _warn_prompt_cache_conditions(
        model: str, system: str, user: str, injection_points, request_provider: str | None = None
    ) -> None:
        """Warn once per process when an enabled prompt-cache config cannot take effect.

        LiteLLM skips Anthropic prompt caching silently when the model does not support it or
        the cached prefix stays below the model's ``prompt_cache_min_tokens``. Both conditions
        are knowable before the call, so surface them instead of leaving the operator blind.
        Best effort: a metadata gap or estimate failure skips the check, never fails the call.
        """
        if not isinstance(model, str) or not model:
            return
        is_claude_named = "claude" in model.lower()
        is_anthropic_provider = request_provider in _ANTHROPIC_CACHE_REQUEST_PROVIDERS
        if not is_claude_named and not is_anthropic_provider:
            # cache_control_injection_points is an Anthropic-only kwarg; a config pointing at
            # another provider (or a model identifier that cannot resolve as Anthropic) will
            # never attach, so warn instead of silently dropping it in a debug line.
            _log_anthropic_cache_warning(
                model, "the request does not route to an Anthropic Claude model"
            )
            return
        try:
            supports = litellm.utils.supports_prompt_caching(model)
        except Exception:
            return
        if supports is False and is_claude_named:
            # Conclusive only for a model identifier we recognize; a provider-aliased model
            # (e.g. anthropic/my-deployment) may simply be absent from litellm's cost map.
            _log_anthropic_cache_warning(model, "the model does not support prompt caching")
            return
        try:
            min_tokens = litellm.get_model_info(model).get("prompt_cache_min_tokens")
        except Exception:
            return
        if not isinstance(min_tokens, int) or isinstance(min_tokens, bool) or min_tokens <= 0:
            return
        cached_tokens = MessagesMixin._estimate_cached_prefix_tokens(system, user, injection_points)
        if 0 < cached_tokens < min_tokens:
            _log_anthropic_cache_warning(
                model,
                f"the cached prefix is below the model's {min_tokens} token minimum",
            )

    @staticmethod
    def _estimate_cached_prefix_tokens(system: str, user: str, injection_points) -> int:
        """Estimate the tokens in the prompt segment the injection points will cache.

        A cache_control breakpoint caches everything from the start of the prompt up to the
        targeted message, so the estimate counts the targeted messages plus every message
        before them (system, then user in this handler's call shape). Returns 0 when none of
        the points targets a supported role or the estimate cannot be produced, which skips
        the below-minimum check entirely.
        """
        targets_user = any(
            isinstance(point, dict) and point.get("role") == "user" for point in injection_points
        )
        if not any(isinstance(point, dict) and point.get("role") in ("system", "user")
                   for point in injection_points):
            return 0
        try:
            from pr_agent.algo.token_handler import TokenEncoder

            encoder = TokenEncoder.get_token_encoder("anthropic/claude")
            system_tokens = len(encoder.encode(system or "", disallowed_special=()))
            user_tokens = len(encoder.encode(user or "", disallowed_special=()))
        except Exception:
            system_tokens = len(system or "") // 4
            user_tokens = len(user or "") // 4
        cached_tokens = system_tokens + (user_tokens if targets_user else 0)
        cached_framing = _CACHE_MESSAGE_FRAMING_ALLOWANCE * (2 if targets_user else 1) + _CACHE_REPLY_FRAMING_ALLOWANCE
        return cached_tokens + cached_framing

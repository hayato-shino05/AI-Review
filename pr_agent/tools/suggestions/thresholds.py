from pr_agent.config_loader import get_settings
from pr_agent.log import get_logger


# TODO: in 1.0, remove the deprecated "commitable_code_suggestions" fallback in
# get_committable_code_suggestions() below, its entry in
# config_security.PER_DIRECTORY_HOST_ONLY_KEYS_BY_SECTION, and the deprecation note in
# docs/docs/tools/improve.mdx. The flag guards the one-off warning it emits.
_deprecated_spellings_warned = False


def _as_threshold(setting_name: str, default: int, minimum: int) -> int:
    """Read a score threshold as an int, so a quoted or unusable value cannot fail the run."""
    value = get_settings().get(setting_name, default)
    try:
        return max(minimum, int(value))
    except (TypeError, ValueError, OverflowError):
        get_logger().warning(f"{setting_name} is not a number ({value!r}), using {default}")
        return default


def get_suggestions_score_threshold() -> int:
    return _as_threshold("pr_code_suggestions.suggestions_score_threshold", 1, 1)


def get_dual_publishing_score_threshold() -> int:
    return _as_threshold("pr_code_suggestions.dual_publishing_score_threshold", 0, 0)


_REFLECTION_FAILURE_SCORE_WHY = "Self-reflection unavailable; score not model-assigned"


def get_reflection_failure_score() -> int:
    """Score for suggestions the model never vetted because self-reflection was unavailable.

    Clamped at 0 and defaults to 7 so a malformed value cannot fail the run. Setting it below
    pr_code_suggestions.suggestions_score_threshold drops those unvetted suggestions.
    """
    return _as_threshold("pr_code_suggestions.score_on_reflection_failure", 7, 0)


def apply_reflection_failure_score(suggestions: list[dict]) -> None:
    """Assign the configured fallback score and mark it as not model-assigned."""
    score = get_reflection_failure_score()
    for suggestion in suggestions:
        suggestion["score"] = score
        suggestion["score_why"] = _REFLECTION_FAILURE_SCORE_WHY


def filter_suggestions_by_score_threshold(suggestions: list[dict], call_index: int = 0) -> list[dict]:
    """Keep suggestions scored at or above pr_code_suggestions.suggestions_score_threshold.

    A suggestion whose score cannot be read is dropped, as before.
    """
    score_threshold = get_suggestions_score_threshold()
    kept = []
    for i, suggestion in enumerate(suggestions):
        try:
            score = int(suggestion.get("score", 1))
        except Exception as e:
            get_logger().error(
                f"Error getting PR diff for suggestion {i} in call {call_index}, error: {e}",
                artifact={"prediction": suggestion})
            continue
        if score >= score_threshold:
            kept.append(suggestion)
        else:
            get_logger().info(
                f"Removing suggestions {i} from call {call_index}, because score is {score}, "
                f"and score_threshold is {score_threshold}",
                artifact=suggestion)
    return kept


def get_committable_code_suggestions() -> bool:
    """Whether suggestions publish as committable inline comments.

    ``commitable_code_suggestions`` was the public key from v0.22 until the pre-1.0 typo fix, so
    it stays readable as a deprecated fallback: existing ``.pr_agent.toml`` files and pasted
    ``/improve`` overrides keep working instead of silently reverting to table output.

    The mode is enabled when *either* spelling is true, so the one set to true takes priority:
    the canonical key wins when it is true, and a stale deprecated alias still enables the mode
    when the canonical key is false. The canonical key cannot override the alias to false
    because its default in configuration.toml is also false, leaving "unset" indistinguishable
    from an explicit false after the settings merge; making the canonical key win outright
    would silently disable every configuration that only sets the deprecated spelling.
    """
    global _deprecated_spellings_warned
    # Either spelling set to true enables the mode, so whichever is true takes priority: check
    # the canonical key first, then fall back to the deprecated alias.
    if get_settings().pr_code_suggestions.committable_code_suggestions:
        return True
    # The deprecated key is absent from configuration.toml, so read it with a default instead of
    # attribute access. Both spellings are spelled out literally so the dead-key ledger in
    # tests/unittest/test_config_dead_keys.py can still see the canonical reader.
    deprecated = bool(get_settings().pr_code_suggestions.get("commitable_code_suggestions", False))
    # The caller may sit in a per-suggestion loop, so report the deprecated spelling only once.
    if deprecated and not _deprecated_spellings_warned:
        _deprecated_spellings_warned = True
        get_logger().warning(
            "pr_code_suggestions.commitable_code_suggestions is deprecated and will be removed in "
            "1.0; rename it to pr_code_suggestions.committable_code_suggestions"
        )
    return deprecated

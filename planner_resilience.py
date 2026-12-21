"""Bounded recovery policy for structured Planner completions."""

from execution_hardening import retryable_provider_error

# Keep the normal request conservative; expand only after an explicit length stop.
PLANNER_MAX_OUTPUT_TOKENS = 8192
PLANNER_RETRY_MAX_OUTPUT_TOKENS = 12288
PLANNER_REASONING_EFFORT = "low"


def planner_response_is_empty(content):
    """Return True for missing/blank assistant content."""
    return not isinstance(content, str) or not content.strip()


def planner_output_token_limit(attempt, previous_finish_reason=None):
    """Expand the single bounded retry only when the provider reports length."""
    if int(attempt) == 2 and previous_finish_reason == "length":
        return PLANNER_RETRY_MAX_OUTPUT_TOKENS
    return PLANNER_MAX_OUTPUT_TOKENS


def planner_error_is_retryable(
    error,
    empty_completion=False,
    invalid_json_response=False,
    finish_reason=None,
):
    """Retry malformed structured output once, as well as transient provider errors."""
    return bool(
        empty_completion
        or invalid_json_response
        or finish_reason == "length"
        or retryable_provider_error(error)
    )

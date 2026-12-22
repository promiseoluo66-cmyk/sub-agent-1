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

# Builder responses wrap complete files in JSON, so they need the same bounded
# recovery policy as Planner responses. Expand only after an explicit length stop.
BUILDER_MAX_OUTPUT_TOKENS = 32768
BUILDER_RETRY_MAX_OUTPUT_TOKENS = 65536


def builder_output_token_limit(attempt, previous_finish_reason=None):
    """Return a larger one-time output allowance only after finish_reason=length."""
    if int(attempt) == 2 and previous_finish_reason == "length":
        return BUILDER_RETRY_MAX_OUTPUT_TOKENS
    return BUILDER_MAX_OUTPUT_TOKENS


def builder_error_is_retryable(
    error, finish_reason=None, invalid_json_response=False
):
    """Retry truncation, malformed JSON, and transient provider/transport errors."""
    return bool(
        finish_reason == "length"
        or invalid_json_response
        or retryable_provider_error(error)
    )

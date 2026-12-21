"""Bounded recovery policy for structured Planner completions."""

from execution_hardening import retryable_provider_error

# The provider reported exhausting all 4,096 output tokens during reasoning.
# Give the structured plan enough headroom and explicitly request low reasoning.
PLANNER_MAX_OUTPUT_TOKENS = 8192
PLANNER_REASONING_EFFORT = "low"


def planner_response_is_empty(content):
    """Return True for missing/blank assistant content, not for malformed JSON."""
    return not isinstance(content, str) or not content.strip()


def planner_error_is_retryable(error, empty_completion=False):
    """Retry empty successful completions as well as transient transport/HTTP errors."""
    return bool(empty_completion) or retryable_provider_error(error)

import unittest

from planner_resilience import (
    PLANNER_MAX_OUTPUT_TOKENS,
    PLANNER_REASONING_EFFORT,
    planner_error_is_retryable,
    planner_response_is_empty,
)


class _Response:
    def __init__(self, status_code):
        self.status_code = status_code


class _ProviderError(Exception):
    def __init__(self, status_code):
        self.response = _Response(status_code)


class PlannerResilienceTests(unittest.TestCase):
    def test_planner_uses_more_output_headroom_and_low_reasoning(self):
        self.assertEqual(PLANNER_MAX_OUTPUT_TOKENS, 8192)
        self.assertEqual(PLANNER_REASONING_EFFORT, "low")

    def test_empty_or_missing_content_is_detected(self):
        for content in (None, "", "  ", "\\n\\t"):
            with self.subTest(content=content):
                self.assertTrue(planner_response_is_empty(content))
        self.assertFalse(planner_response_is_empty('{"steps": []}'))

    def test_empty_completion_is_retryable_even_when_http_200(self):
        self.assertTrue(planner_error_is_retryable(ValueError("empty"), empty_completion=True))

    def test_non_transient_validation_error_is_not_retryable(self):
        self.assertFalse(planner_error_is_retryable(ValueError("invalid plan")))

    def test_transient_provider_error_remains_retryable(self):
        self.assertTrue(planner_error_is_retryable(_ProviderError(503)))
        self.assertFalse(planner_error_is_retryable(_ProviderError(400)))


if __name__ == "__main__":
    unittest.main()

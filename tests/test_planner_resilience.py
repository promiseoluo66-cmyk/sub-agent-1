import unittest

from planner_resilience import (
    PLANNER_MAX_OUTPUT_TOKENS,
    PLANNER_RETRY_MAX_OUTPUT_TOKENS,
    PLANNER_REASONING_EFFORT,
    planner_error_is_retryable,
    planner_output_token_limit,
    planner_response_is_empty,
    BUILDER_MAX_OUTPUT_TOKENS,
    BUILDER_RETRY_MAX_OUTPUT_TOKENS,
    builder_output_token_limit,
    builder_error_is_retryable,
)


class _Response:
    def __init__(self, status_code):
        self.status_code = status_code


class _ProviderError(Exception):
    def __init__(self, status_code):
        self.response = _Response(status_code)


class PlannerResilienceTests(unittest.TestCase):
    def test_planner_uses_bounded_output_headroom_and_low_reasoning(self):
        self.assertEqual(PLANNER_MAX_OUTPUT_TOKENS, 8192)
        self.assertEqual(PLANNER_RETRY_MAX_OUTPUT_TOKENS, 12288)
        self.assertEqual(PLANNER_REASONING_EFFORT, "low")

    def test_empty_or_missing_content_is_detected(self):
        for content in (None, "", "  ", "\n\t"):
            with self.subTest(content=content):
                self.assertTrue(planner_response_is_empty(content))
        self.assertFalse(planner_response_is_empty('{"steps": []}'))

    def test_empty_completion_is_retryable_even_when_http_200(self):
        self.assertTrue(planner_error_is_retryable(ValueError("empty"), empty_completion=True))

    def test_unterminated_or_invalid_json_is_retryable(self):
        malformed = ValueError("incomplete JSON: Unterminated string")
        self.assertTrue(
            planner_error_is_retryable(malformed, invalid_json_response=True)
        )

    def test_length_finish_reason_is_retryable(self):
        self.assertTrue(
            planner_error_is_retryable(
                ValueError("invalid response"), finish_reason="length"
            )
        )

    def test_retry_output_increases_only_after_explicit_length_stop(self):
        self.assertEqual(planner_output_token_limit(1), 8192)
        self.assertEqual(planner_output_token_limit(2, "stop"), 8192)
        self.assertEqual(planner_output_token_limit(2, "length"), 12288)
        self.assertEqual(planner_output_token_limit(3, "length"), 8192)


    def test_builder_uses_bounded_output_headroom(self):
        self.assertGreaterEqual(BUILDER_MAX_OUTPUT_TOKENS, 32768)
        self.assertEqual(BUILDER_MAX_OUTPUT_TOKENS, 32768)
        self.assertEqual(BUILDER_RETRY_MAX_OUTPUT_TOKENS, 65536)

    def test_builder_expands_output_only_after_length_stop(self):
        self.assertEqual(builder_output_token_limit(1), 32768)
        self.assertEqual(builder_output_token_limit(2, "stop"), 32768)
        self.assertEqual(builder_output_token_limit(2, "length"), 65536)
        self.assertEqual(builder_output_token_limit(3, "length"), 32768)

    def test_synthetic_200_line_builder_file_is_written_completely(self):
        import json
        import tempfile
        from pathlib import Path
        from builder_output import write_builder_response

        content = "\n".join(f"VALUE_{index} = {index}" for index in range(200)) + "\n"
        response = json.dumps({"path": "generated/large_fixture.py", "content": content})
        with tempfile.TemporaryDirectory() as directory:
            written = write_builder_response(response, "stop", "generated/large_fixture.py", directory)
            saved = (Path(directory) / written).read_text(encoding="utf-8")
            self.assertEqual(saved, content)
            self.assertEqual(len(saved.splitlines()), 200)
            compile(saved, written, "exec")

    def test_truncated_builder_response_never_writes_target_file(self):
        import tempfile
        from pathlib import Path
        from builder_output import BuilderOutputTooLarge, write_builder_response

        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "generated" / "partial.py"
            with self.assertRaises(BuilderOutputTooLarge):
                write_builder_response('{"path":"generated/partial.py","content":"x=1', "length", "generated/partial.py", directory)
            self.assertFalse(target.exists())

    def test_builder_retries_length_and_invalid_json_responses(self):
        self.assertTrue(
            builder_error_is_retryable(
                ValueError("truncated"), finish_reason="length"
            )
        )
        self.assertTrue(
            builder_error_is_retryable(
                ValueError("invalid JSON"), invalid_json_response=True
            )
        )

    def test_builder_does_not_retry_non_transient_validation_error(self):
        self.assertFalse(
            builder_error_is_retryable(ValueError("path mismatch"))
        )

    def test_builder_keeps_transient_provider_retries(self):
        self.assertTrue(builder_error_is_retryable(_ProviderError(503)))
        self.assertFalse(builder_error_is_retryable(_ProviderError(400)))

    def test_non_transient_validation_error_is_not_retryable(self):
        self.assertFalse(planner_error_is_retryable(ValueError("invalid plan")))

    def test_transient_provider_error_remains_retryable(self):
        self.assertTrue(planner_error_is_retryable(_ProviderError(503)))
        self.assertFalse(planner_error_is_retryable(_ProviderError(400)))


if __name__ == "__main__":
    unittest.main()

import os
import sys
import unittest

from execution_hardening import retry_delay_seconds, retryable_provider_error, run_isolated_command


class _Response:
    def __init__(self, status_code):
        self.status_code = status_code


class _RateLimitError(Exception):
    def __init__(self, status):
        self.response = _Response(status)


class APIConnectionError(Exception):
    pass


class ExecutionHardeningTests(unittest.TestCase):
    def test_retry_after_seconds_and_milliseconds_are_honored(self):
        self.assertEqual(retry_delay_seconds({"Retry-After": "7"}, 1), 7.0)
        self.assertAlmostEqual(retry_delay_seconds({"retry-after-ms": "1250"}, 1), 1.25)

    def test_retry_after_is_capped_and_invalid_values_fall_back(self):
        self.assertEqual(retry_delay_seconds({"retry-after": "999"}, 2, maximum=20), 20.0)
        self.assertEqual(retry_delay_seconds({}, 4), 8.0)
        self.assertEqual(retry_delay_seconds({"retry-after": "invalid"}, 1), 1.0)

    def test_only_transient_provider_failures_are_retried(self):
        self.assertTrue(retryable_provider_error(APIConnectionError("network")))
        self.assertTrue(retryable_provider_error(_RateLimitError(429)))
        self.assertTrue(retryable_provider_error(_RateLimitError(503)))
        self.assertFalse(retryable_provider_error(_RateLimitError(400)))

    def test_command_runs_without_shell_and_returns_output(self):
        code, output = run_isolated_command(
            sys.executable + ' -c "print(42)"', 5
        )
        self.assertEqual(code, 0)
        self.assertIn("42", output)

    def test_shell_operators_are_rejected(self):
        with self.assertRaises(ValueError):
            run_isolated_command("echo safe && echo unsafe", 5)

    def test_provider_credentials_are_not_inherited(self):
        os.environ["LLM_API_KEY"] = "must-not-leak"
        try:
            command = (
                sys.executable + ' -c "import os; print(os.getenv(chr(76)+chr(76)+chr(77)+chr(95)+chr(65)+chr(80)+chr(73)+chr(95)+chr(75)+chr(69)+chr(89), chr(109)+chr(105)+chr(115)+chr(115)+chr(105)+chr(110)+chr(103)))"'
            )
            code, output = run_isolated_command(command, 5)
            self.assertEqual(code, 0)
            self.assertIn("missing", output)
            self.assertNotIn("must-not-leak", output)
        finally:
            os.environ.pop("LLM_API_KEY", None)

    def test_r2_credentials_are_not_inherited(self):
        os.environ["R2_ACCESS_KEY_ID"] = "r2-access-must-not-leak"
        os.environ["R2_SECRET_ACCESS_KEY"] = "r2-secret-must-not-leak"
        try:
            command = sys.executable + " -c 'import os; print(os.getenv(\\"R2_ACCESS_KEY_ID\\", \\"missing\\")); print(os.getenv(\\"R2_SECRET_ACCESS_KEY\\", \\"missing\\"))'"
            code, output = run_isolated_command(command, 5)
            self.assertEqual(code, 0)
            self.assertEqual(output.strip().splitlines(), ["missing", "missing"])
            self.assertNotIn("must-not-leak", output)
        finally:
            os.environ.pop("R2_ACCESS_KEY_ID", None)
            os.environ.pop("R2_SECRET_ACCESS_KEY", None)

    def test_timeout_terminates_command(self):
        command = sys.executable + ' -c "import time; time.sleep(5)"'
        code, output = run_isolated_command(command, 1)
        self.assertEqual(code, 124)
        self.assertIn("timed out", output)


if __name__ == "__main__":
    unittest.main()

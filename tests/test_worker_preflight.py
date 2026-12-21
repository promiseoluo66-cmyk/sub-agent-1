import unittest

from worker_preflight import (
    DEFAULT_MAX_RUN_SECONDS,
    DEFAULT_MAX_STEPS_PER_RUN,
    MAX_MAX_RUN_SECONDS,
    MAX_PLAN_STEPS,
    MAX_STEPS_PER_RUN,
    parse_max_run_seconds,
    parse_max_steps_per_run,
    resolve_max_steps_per_run,
    validate_plan_size,
)


class WorkerPreflightTests(unittest.TestCase):
    def test_workflow_finalizer_keeps_head_sha_nested(self):
        from pathlib import Path
        workflow = Path(".github/workflows/agent.yml").read_text()
        self.assertIn('details = payload.setdefault("details", {})', workflow)
        self.assertIn('details["head_sha"] = subprocess.check_output(', workflow)
        self.assertNotIn('payload["head_sha"] = subprocess.check_output(', workflow)

    def test_workflow_job_timeout_is_bounded_to_two_hours(self):
        from pathlib import Path
        workflow = Path(".github/workflows/agent.yml").read_text()
        self.assertIn("timeout-minutes: 120", workflow)
        self.assertNotIn("timeout-minutes: 350", workflow)

    def test_worker_deadline_is_configured_before_state_load_and_planner(self):
        from pathlib import Path
        source = Path("worker_loop.py").read_text()
        main = source.split("def main():", 1)[1]
        self.assertLess(main.index("configure_deadline("), main.index("state = load_state()"))
        self.assertIn("timeout=remaining_timeout(120)", source)
        self.assertIn("run_deadline = time.monotonic() + max_run_seconds - 300", main)

    def test_b2_requests_have_bounded_connect_read_and_retry_settings(self):
        from pathlib import Path
        source = Path("b2_workspace.py").read_text()
        self.assertIn("connect_timeout=10", source)
        self.assertIn("read_timeout=30", source)
        self.assertIn('retries={"max_attempts": 2, "mode": "standard"}', source)

    def test_plan_accepts_25_steps(self):
        steps = [{"id": index} for index in range(1, 26)]
        self.assertEqual(len(validate_plan_size(steps)), MAX_PLAN_STEPS)

    def test_plan_rejects_26_steps(self):
        with self.assertRaisesRegex(ValueError, "between 1 and 25"):
            validate_plan_size([{"id": index} for index in range(1, 27)])

    def test_plan_rejects_non_list_and_empty_plan(self):
        for value in (None, {}, []):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_plan_size(value)

    def test_run_seconds_default_is_valid_and_below_job_timeout(self):
        self.assertEqual(parse_max_run_seconds(), DEFAULT_MAX_RUN_SECONDS)
        self.assertEqual(DEFAULT_MAX_RUN_SECONDS, 5_400)
        self.assertLess(DEFAULT_MAX_RUN_SECONDS, MAX_MAX_RUN_SECONDS)

    def test_run_seconds_accepts_upper_bound_and_rejects_out_of_range(self):
        self.assertEqual(parse_max_run_seconds("6600"), MAX_MAX_RUN_SECONDS)
        for value in ("bad", "59", "6601", "19800"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_max_run_seconds(value)

    def test_steps_per_run_defaults_to_two(self):
        self.assertEqual(parse_max_steps_per_run(), DEFAULT_MAX_STEPS_PER_RUN)
        self.assertEqual(DEFAULT_MAX_STEPS_PER_RUN, 2)

    def test_steps_per_run_allows_bounded_five_step_test_override(self):
        self.assertEqual(parse_max_steps_per_run("5"), MAX_STEPS_PER_RUN)

    def test_ordinary_tasks_cannot_receive_five_step_override(self):
        self.assertEqual(
            resolve_max_steps_per_run("ordinary-task", "pre-run-task", "5"),
            DEFAULT_MAX_STEPS_PER_RUN,
        )
        self.assertEqual(
            resolve_max_steps_per_run("pre-run-task", "", "5"),
            DEFAULT_MAX_STEPS_PER_RUN,
        )

    def test_allowlisted_pre_run_task_receives_bounded_override(self):
        self.assertEqual(
            resolve_max_steps_per_run("pre-run-task", "pre-run-task", "5"),
            MAX_STEPS_PER_RUN,
        )

    def test_steps_per_run_rejects_unbounded_or_invalid_values(self):
        for value in ("bad", "0", "6", "40"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_max_steps_per_run(value)


if __name__ == "__main__":
    unittest.main()

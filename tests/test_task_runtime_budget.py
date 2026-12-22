import unittest

from task_runtime_budget import account_active_runtime, task_runtime_exceeded


class TaskRuntimeBudgetTests(unittest.TestCase):
    def test_accumulates_worker_runtime_across_runs(self):
        state = {"max_total_hours": 12, "active_runtime_seconds": 100}
        self.assertEqual(account_active_runtime(state, 25.5), 125.5)
        self.assertEqual(account_active_runtime(state, 10), 135.5)

    def test_legacy_checkpoint_excludes_idle_wall_clock_age(self):
        state = {
            "started_at": "2026-12-21T17:00:31Z",
            "last_updated": "2026-12-22T19:28:59Z",
            "max_total_hours": 12,
        }
        self.assertFalse(task_runtime_exceeded(state, 60))

    def test_blocks_when_cumulative_active_runtime_exceeds_limit(self):
        state = {"max_total_hours": 12, "active_runtime_seconds": 12 * 3600 - 5}
        self.assertFalse(task_runtime_exceeded(state, 5))
        self.assertTrue(task_runtime_exceeded(state, 5.001))

    def test_default_limit_and_runtime_are_backward_compatible(self):
        self.assertFalse(task_runtime_exceeded({}))
        self.assertTrue(task_runtime_exceeded({"active_runtime_seconds": 12 * 3600 + 1}))

    def test_rejects_invalid_runtime_values(self):
        for state, pending in [
            ({"active_runtime_seconds": -1}, 0),
            ({"active_runtime_seconds": float("nan")}, 0),
            ({"max_total_hours": True}, 0),
            ({}, -1),
        ]:
            with self.subTest(state=state, pending=pending):
                with self.assertRaises(ValueError):
                    task_runtime_exceeded(state, pending)

    def test_rejects_non_object_state(self):
        with self.assertRaises(ValueError):
            account_active_runtime([], 1)


if __name__ == "__main__":
    unittest.main()

"""Unit tests for safe reconciliation of blocked worker task state."""

import tempfile
import unittest
from pathlib import Path

from worker_recovery import reconcile_blocked_state


class ReconcileBlockedStateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        for name in ("store.py", "cli.py", "test_store.py", "test_cli.py"):
            (self.root / name).write_text("# existing deliverable\\n", encoding="utf-8")
        self.state = {
            "task_id": "original-task",
            "status": "blocked",
            "blocked_reason": "step 3 failed",
            "steps": [
                {"id": 1, "target_file": "store.py", "verify": "verify-1", "done": True, "attempts": 1},
                {"id": 2, "target_file": "cli.py", "verify": "verify-2", "done": True, "attempts": 1},
                {"id": 3, "target_file": "test_store.py", "verify": "verify-3", "done": False, "attempts": 2},
                {"id": 4, "target_file": "test_cli.py", "verify": "verify-4", "done": False, "attempts": 0},
                {"id": 5, "target_file": "README.md", "verify": "verify-5", "done": False, "attempts": 0},
            ],
            "history": [],
        }

    def tearDown(self):
        self.temp.cleanup()

    def test_recovers_only_existing_deliverables_that_pass_verification(self):
        calls = []
        def verify(command):
            calls.append(command)
            return (0, "ok")
        verified = reconcile_blocked_state(
            self.state, verify,
            file_exists=lambda name: (self.root / name).is_file(),
        )
        self.assertEqual(verified, [1, 2, 3, 4])
        self.assertEqual(calls, ["verify-1", "verify-2", "verify-3", "verify-4"])
        self.assertEqual([step["done"] for step in self.state["steps"]], [True, True, True, True, False])
        self.assertEqual(self.state["steps"][2]["attempts"], 2)
        self.assertEqual(self.state["status"], "in_progress")
        self.assertIsNone(self.state["blocked_reason"])

    def test_failed_existing_deliverable_is_reset_for_normal_retry(self):
        def verify(command):
            return (1, "test failed") if command == "verify-3" else (0, "ok")
        reconcile_blocked_state(
            self.state, verify,
            file_exists=lambda name: (self.root / name).is_file(),
        )
        step = self.state["steps"][2]
        self.assertFalse(step["done"])
        self.assertEqual(step["attempts"], 0)
        self.assertIn("test failed", step["last_error"])

    def test_missing_deliverable_stays_pending(self):
        reconcile_blocked_state(
            self.state, lambda command: (0, "ok"),
            file_exists=lambda name: (self.root / name).is_file(),
        )
        step = self.state["steps"][4]
        self.assertFalse(step["done"])
        self.assertEqual(step["attempts"], 0)
        self.assertIn("missing", step["last_error"])

    def test_rejects_non_blocked_state(self):
        self.state["status"] = "in_progress"
        with self.assertRaisesRegex(ValueError, "only a blocked task"):
            reconcile_blocked_state(self.state, lambda command: (0, "ok"))

    def test_rejects_unsafe_target_path(self):
        self.state["steps"][0]["target_file"] = "../outside.py"
        with self.assertRaisesRegex(ValueError, "unsafe"):
            reconcile_blocked_state(self.state, lambda command: (0, "ok"))


if __name__ == "__main__":
    unittest.main()

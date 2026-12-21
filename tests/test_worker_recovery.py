import tempfile
import unittest
from pathlib import Path

from task_state import load_current_state, save_partitioned_state
from worker_recovery import reconcile_blocked_state


class RecoverySafetyTests(unittest.TestCase):
    def _state(self, target="src/app.py"):
        return {
            "status": "blocked",
            "steps": [{
                "id": 1,
                "target_file": target,
                "verify": "true",
                "attempts": 2,
                "done": False,
                "last_error": "previous failure",
            }],
        }

    def test_reconciles_verified_deliverable(self):
        state = self._state()
        verified = reconcile_blocked_state(
            state, lambda command: (0, "ok"), file_exists=lambda path: True
        )
        self.assertEqual(verified, [1])
        self.assertTrue(state["steps"][0]["done"])
        self.assertEqual(state["status"], "in_progress")

    def test_resumes_planner_failure_checkpoint_without_steps_and_preserves_budget(self):
        state = {
            "task_id": "taskforge-25-step-acceptance-001",
            "project_id": "taskforge-25-step-acceptance-001",
            "status": "blocked",
            "blocked_reason": "Planner returned empty message content",
            "steps": [],
            "token_budget": 1_000_000,
            "max_llm_calls": 60,
            "llm_calls_used": 1,
            "token_usage": {"input": 1108, "output": 4096},
            "max_steps_per_run": 5,
            "workspace_backend": "backblaze_b2",
            "history": [],
        }
        verified = reconcile_blocked_state(state, lambda command: (0, "unused"))
        self.assertEqual(verified, [])
        self.assertEqual(state["status"], "in_progress")
        self.assertIsNone(state["blocked_reason"])
        self.assertEqual(state["task_id"], "taskforge-25-step-acceptance-001")
        self.assertEqual(state["project_id"], "taskforge-25-step-acceptance-001")
        self.assertEqual(state["token_budget"], 1_000_000)
        self.assertEqual(state["max_llm_calls"], 60)
        self.assertEqual(state["llm_calls_used"], 1)
        self.assertEqual(state["token_usage"], {"input": 1108, "output": 4096})
        self.assertEqual(state["max_steps_per_run"], 5)
        self.assertEqual(state["workspace_backend"], "backblaze_b2")
        self.assertEqual(state["history"][-1]["reason"], "no_plan_to_reconcile")

    def test_reconciles_missing_deliverable(self):
        state = self._state()
        verified = reconcile_blocked_state(
            state, lambda command: (0, "ok"), file_exists=lambda path: False
        )
        self.assertEqual(verified, [])
        self.assertFalse(state["steps"][0]["done"])
        self.assertEqual(state["steps"][0]["attempts"], 0)

    def test_rejects_non_blocked_state(self):
        state = self._state()
        state["status"] = "in_progress"
        with self.assertRaises(ValueError):
            reconcile_blocked_state(state, lambda command: (0, "ok"))

    def test_persisted_interrupted_checkpoint_can_be_reloaded(self):
        with tempfile.TemporaryDirectory() as root:
            state = {
                "task_id": "task-12345678",
                "status": "blocked",
                "steps": [
                    {"id": 1, "target_file": "src/base.py", "verify": "true", "done": True},
                    {"id": 2, "target_file": "src/next.py", "verify": "true", "depends_on": [1], "done": False, "attempts": 1, "last_error": "interrupted"},
                ],
                "history": [],
            }
            Path(root, "src").mkdir()
            Path(root, "src", "base.py").write_text("BASE = True", encoding="utf-8")
            save_partitioned_state(state, root)
            restored = load_current_state(root)
            self.assertEqual(restored["status"], "blocked")
            self.assertEqual(restored["steps"][1]["last_error"], "interrupted")
            verified = reconcile_blocked_state(
                restored, lambda command: (0, "ok"),
                file_exists=lambda path: Path(root, path).is_file(), root=root,
            )
            self.assertEqual(verified, [1])
            self.assertEqual(restored["status"], "in_progress")
            self.assertFalse(restored["steps"][1]["done"])
            self.assertEqual(restored["steps"][1]["attempts"], 0)
            self.assertEqual(restored["history"][-1]["event"], "blocked_task_reconciled")


if __name__ == "__main__":
    unittest.main()

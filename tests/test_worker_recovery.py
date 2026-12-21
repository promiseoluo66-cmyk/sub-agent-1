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
        self.assertEqual(state["status"], "in_progress")
        self.assertTrue(state["steps"][0]["done"])
        self.assertIsNone(state["steps"][0]["last_error"])

    def test_resets_missing_or_failing_deliverables(self):
        state = self._state()
        reconcile_blocked_state(
            state, lambda command: (1, "still failing"), file_exists=lambda path: True
        )
        step = state["steps"][0]
        self.assertFalse(step["done"])
        self.assertEqual(step["attempts"], 0)
        self.assertEqual(step["last_error"], "still failing")

    def test_rejects_windows_and_traversal_paths_before_verification(self):
        for target in (r"..\outside.py", r"C:\outside.py", "src/../../outside.py"):
            with self.subTest(target=target):
                state = self._state(target)
                called = []
                with self.assertRaises(ValueError):
                    reconcile_blocked_state(
                        state,
                        lambda command: called.append(command) or (0, "ok"),
                        file_exists=lambda path: True,
                    )
                self.assertEqual(called, [])

    def test_rejects_git_and_sensitive_project_paths(self):
        for target in (".git/config", ".env", "secrets.json"):
            with self.subTest(target=target):
                state = self._state(target)
                with self.assertRaises(ValueError):
                    reconcile_blocked_state(
                        state, lambda command: (0, "ok"), file_exists=lambda path: True
                    )

    def test_allows_project_state_json_deliverable(self):
        state = self._state("state.json")
        verified = reconcile_blocked_state(
            state, lambda command: (0, "ok"), file_exists=lambda path: True
        )
        self.assertEqual(verified, [1])


    def test_failed_upstream_verification_invalidates_completed_descendants(self):
        state = {
            "status": "blocked",
            "steps": [
                {"id": "base", "target_file": "src/base.py", "verify": "base",
                 "done": True, "attempts": 1, "verification": {"passed": True},
                 "result": "stale"},
                {"id": "child", "target_file": "src/child.py", "verify": "child",
                 "depends_on": ["base"], "done": True, "attempts": 2,
                 "verification": {"passed": True}},
                {"id": "independent", "target_file": "src/other.py", "verify": "independent",
                 "done": True, "attempts": 1},
            ],
            "history": [],
        }
        reconcile_blocked_state(
            state, lambda command: (1, "base verification failed") if command == "base" else (0, "ok"),
            file_exists=lambda path: True,
        )
        by_id = {step["id"]: step for step in state["steps"]}
        self.assertFalse(by_id["base"]["done"])
        self.assertNotIn("verification", by_id["base"])
        self.assertNotIn("result", by_id["base"])
        self.assertFalse(by_id["child"]["done"])
        self.assertEqual(by_id["child"]["attempts"], 0)
        self.assertNotIn("verification", by_id["child"])
        self.assertTrue(by_id["independent"]["done"])
        events = [event for event in state["history"]
                  if event.get("event") == "dependency_invalidation"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["invalidated_step_ids"], ["child"])

    def test_interrupted_checkpoint_roundtrips_and_resumes_only_after_reverification(self):
        with tempfile.TemporaryDirectory() as root:
            state = {
                "task_id": "interrupted-task",
                "status": "blocked",
                "blocked_reason": "execution interrupted",
                "history": [{"event": "run_wallclock_checkpoint", "steps_this_run": 1}],
                "steps": [
                    {"id": 1, "target_file": "src/base.py", "verify": "base-check",
                     "done": True, "attempts": 1},
                    {"id": 2, "target_file": "src/next.py", "verify": "next-check",
                     "depends_on": [1], "done": False, "attempts": 1,
                     "last_error": "interrupted before completion"},
                ],
            }
            Path(root, "src").mkdir()
            Path(root, "src", "base.py").write_text("BASE = True", encoding="utf-8")
            save_partitioned_state(state, root)

            restored = load_current_state(root)
            self.assertEqual(restored["status"], "blocked")
            self.assertEqual(restored["steps"][1]["last_error"], "interrupted before completion")
            verified = reconcile_blocked_state(
                restored, lambda command: (0, "ok"),
                file_exists=lambda path: Path(root, path).is_file(),
            )
            self.assertEqual(verified, [1])
            self.assertEqual(restored["status"], "in_progress")
            self.assertFalse(restored["steps"][1]["done"])
            self.assertEqual(restored["steps"][1]["attempts"], 0)
            self.assertEqual(
                restored["history"][-1]["event"], "blocked_task_reconciled"
            )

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

    def test_running_step_is_reverified_and_normalized_on_recovery(self):
        state = {
            "status": "blocked", "history": [],
            "steps": [{"id": "interrupted", "target_file": "src/app.py", "verify": "check",
                       "status": "running", "done": False, "attempts": 1}],
        }
        commands = []
        verified = reconcile_blocked_state(
            state, lambda command: commands.append(command) or (0, "verified"),
            file_exists=lambda path: True,
        )
        self.assertEqual(commands, ["check"])
        self.assertEqual(verified, ["interrupted"])
        self.assertTrue(state["steps"][0]["done"])
        self.assertEqual(state["steps"][0]["status"], "completed")

    def test_rejects_non_blocked_state(self):
        state = self._state()
        state["status"] = "in_progress"
        with self.assertRaises(ValueError):
            reconcile_blocked_state(state, lambda command: (0, "ok"))


if __name__ == "__main__":
    unittest.main()

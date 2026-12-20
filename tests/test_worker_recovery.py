import unittest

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

    def test_rejects_reserved_worker_paths(self):
        state = self._state("state.json")
        with self.assertRaises(ValueError):
            reconcile_blocked_state(
                state, lambda command: (0, "ok"), file_exists=lambda path: True
            )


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

    def test_rejects_non_blocked_state(self):
        state = self._state()
        state["status"] = "in_progress"
        with self.assertRaises(ValueError):
            reconcile_blocked_state(state, lambda command: (0, "ok"))


if __name__ == "__main__":
    unittest.main()

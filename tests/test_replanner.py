import copy
import unittest

from replanner import apply_replanned_plan, replan_trigger


class ReplannerTests(unittest.TestCase):
    def test_repeated_step_failure_triggers_replan(self):
        state = {"status": "blocked", "max_step_retries": 2, "steps": [
            {"id": 1, "target_file": "src/a.py", "attempts": 2, "done": False, "last_error": "syntax error"}
        ]}
        trigger = replan_trigger(state)
        self.assertEqual(trigger["kind"], "repeated_step_failure")
        self.assertEqual(trigger["failed_step_id"], "1")

    def test_coherence_failure_triggers_replan(self):
        state = {"status": "blocked", "steps": [], "coherence_report": {
            "passed": False, "findings": [{"code": "BROKEN_IMPORT", "severity": "error", "path": "src/a.py"}]
        }}
        self.assertEqual(replan_trigger(state)["kind"], "coherence_failure")

    def test_budget_exhaustion_does_not_trigger_replan(self):
        state = {"status": "blocked", "blocked_reason": "max_llm_calls exceeded", "steps": []}
        self.assertIsNone(replan_trigger(state))

    def test_replan_limit_is_enforced(self):
        state = {"status": "blocked", "replan_count": 2, "max_replans": 2, "steps": []}
        self.assertIsNone(replan_trigger(state))

    def test_completed_work_is_preserved_and_failed_work_replaced(self):
        state = {
            "status": "blocked", "plan_version": 1, "replan_count": 0,
            "steps": [
                {"id": 1, "target_file": "src/finished.py", "done": True, "attempts": 1},
                {"id": 2, "target_file": "src/broken.py", "done": False, "attempts": 2, "last_error": "bad"},
            ], "history": []
        }
        apply_replanned_plan(state, [{"id": 1, "title": "repair", "target_file": "src/fixed.py", "verify": "true"}],
                             {"kind": "repeated_step_failure", "failed_step_id": "2", "affected_paths": ["src/broken.py"]})
        self.assertEqual([item["id"] for item in state["steps"]], [1, "v2-1"])
        self.assertTrue(state["steps"][0]["done"])
        self.assertFalse(state["steps"][1]["done"])
        self.assertEqual(state["plan_version"], 2)

    def test_downstream_completed_steps_are_invalidated(self):
        state = {"plan_version": 1, "steps": [
            {"id": 1, "target_file": "a.py", "done": False, "depends_on": []},
            {"id": 2, "target_file": "b.py", "done": True, "depends_on": [1]},
            {"id": 3, "target_file": "c.py", "done": True, "depends_on": [2]},
        ], "history": []}
        apply_replanned_plan(state, [{"id": 1, "target_file": "a2.py", "verify": "true"}],
                             {"kind": "repeated_step_failure", "failed_step_id": "1", "affected_paths": ["a.py"]})
        self.assertFalse(state["steps"][0]["done"])
        self.assertEqual(state["steps"][1]["attempts"], 0)
        self.assertFalse(state["steps"][1]["done"])
        self.assertFalse(state["steps"][2]["done"])


    def test_invalid_replanned_dependency_graph_does_not_mutate_state(self):
        state = {
            "plan_version": 1, "replan_count": 0, "status": "blocked",
            "steps": [
                {"id": "base", "target_file": "base.py", "done": False, "depends_on": []},
                {"id": "child", "target_file": "child.py", "done": True,
                 "depends_on": ["base"], "result": "keep-until-commit"},
            ],
            "history": [{"event": "existing"}],
        }
        before = copy.deepcopy(state)
        with self.assertRaisesRegex(ValueError, "missing dependencies"):
            apply_replanned_plan(
                state,
                [{"id": "new", "target_file": "new.py", "verify": "true",
                  "depends_on": ["not-in-plan"]}],
                {"kind": "repeated_step_failure", "failed_step_id": "base",
                 "affected_paths": ["base.py"]},
            )
        self.assertEqual(state, before)

    def test_failed_step_dependency_is_reconnected_to_replacement_with_new_id(self):
        state = {
            "plan_version": 2, "replan_count": 1, "status": "blocked",
            "steps": [
                {"id": "v2-8", "target_file": "src/taskforge/io_transfer.py",
                 "done": False, "attempts": 2, "last_error": "context too large",
                 "depends_on": []},
                {"id": 9, "target_file": "src/taskforge/cli.py", "done": False,
                 "attempts": 0, "depends_on": ["v2-8"]},
            ],
            "history": [],
        }
        apply_replanned_plan(
            state,
            [{"id": 8, "target_file": "src/taskforge/io_transfer.py",
              "verify": "true", "depends_on": []}],
            {"kind": "repeated_step_failure", "failed_step_id": "v2-8",
             "affected_paths": ["src/taskforge/io_transfer.py"]},
        )
        by_id = {str(step["id"]): step for step in state["steps"]}
        self.assertIn("v3-8", by_id)
        self.assertEqual(by_id["9"]["depends_on"], ["v3-8"])
        dependency_graph = __import__("dependency_recovery").dependency_graph
        dependency_graph(state["steps"])

    def test_duplicate_proposed_ids_are_rejected(self):
        state = {"plan_version": 1, "steps": [], "history": []}
        with self.assertRaises(ValueError):
            apply_replanned_plan(state, [{"id": 1}, {"id": 1}], {"kind": "failure"})


if __name__ == "__main__":
    unittest.main()

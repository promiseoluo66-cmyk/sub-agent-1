import unittest

from dependency_recovery import (
    dependency_graph, downstream_step_ids, invalidate_downstream, order_steps,
)


def make_steps():
    # a -> b -> d, a -> c -> d; x is independent.
    return [
        {"id": "d", "depends_on": ["b", "c"], "done": True, "attempts": 3, "result": "stale"},
        {"id": "c", "depends_on": ["a"], "done": True, "attempts": 1},
        {"id": "x", "depends_on": [], "done": True, "attempts": 1},
        {"id": "b", "depends_on": ["a"], "done": True, "attempts": 2},
        {"id": "a", "depends_on": [], "done": False},
    ]


class DependencyRecoveryTests(unittest.TestCase):
    def test_transitive_diamond_invalidation_preserves_independent_work(self):
        state = {"steps": make_steps(), "history": []}
        affected = invalidate_downstream(state, ["a"], "upstream failed", "t1")
        self.assertEqual(set(affected), {"b", "c", "d"})
        by_id = {str(s["id"]): s for s in state["steps"]}
        self.assertTrue(by_id["x"]["done"])
        for step_id in ("b", "c", "d"):
            self.assertFalse(by_id[step_id]["done"])
            self.assertEqual(by_id[step_id]["attempts"], 0)
        self.assertEqual(len(state["history"]), 1)
        self.assertEqual(state["history"][0]["root_step_ids"], ["a"])

    def test_linear_chain_and_multiple_roots(self):
        steps = [
            {"id": "a"}, {"id": "b", "depends_on": ["a"]},
            {"id": "c", "depends_on": ["b"]}, {"id": "d"},
        ]
        self.assertEqual(downstream_step_ids(steps, ["a"]), {"b", "c"})
        self.assertEqual(downstream_step_ids(steps, ["a", "d"]), {"b", "c"})

    def test_unknown_root_and_invalid_graph_fail_closed(self):
        with self.assertRaisesRegex(ValueError, "unknown"):
            downstream_step_ids(make_steps(), ["missing"])
        with self.assertRaisesRegex(ValueError, "missing dependencies"):
            dependency_graph([{"id": "a", "depends_on": ["absent"]}])
        with self.assertRaisesRegex(ValueError, "cannot depend on itself"):
            dependency_graph([{"id": "a", "depends_on": ["a"]}])
        with self.assertRaisesRegex(ValueError, "cycle"):
            dependency_graph([{"id": "a", "depends_on": ["b"]},
                              {"id": "b", "depends_on": ["a"]}])
        with self.assertRaisesRegex(ValueError, "duplicate"):
            dependency_graph([{"id": "a"}, {"id": "a"}])

    def test_invalidation_is_idempotent(self):
        state = {"steps": make_steps(), "history": []}
        invalidate_downstream(state, ["a"], "same cause", "fixed-time")
        first = list(state["history"])
        invalidate_downstream(state, ["a"], "same cause", "fixed-time")
        self.assertEqual(state["history"], first)

    def test_dependency_order_is_stable_and_topological(self):
        ordered = order_steps(make_steps())
        positions = {str(step["id"]): i for i, step in enumerate(ordered)}
        for step in make_steps():
            for dependency in step.get("depends_on", []):
                self.assertLess(positions[dependency], positions[str(step["id"])])

    def test_only_completed_descendants_are_invalidated_and_stale_metadata_cleared(self):
        steps = [{"id": "a"}, {"id": "b", "depends_on": ["a"], "done": False},
                 {"id": "c", "depends_on": ["b"], "done": True, "verification": {"ok": True}}]
        state = {"steps": steps, "history": []}
        invalidate_downstream(state, ["a"], "changed")
        self.assertFalse(steps[1]["done"])
        self.assertFalse(steps[2]["done"])
        self.assertNotIn("verification", steps[2])


if __name__ == "__main__":
    unittest.main()

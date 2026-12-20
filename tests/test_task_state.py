import json
import tempfile
import unittest
from pathlib import Path

from task_state import (
    SCHEMA_VERSION,
    load_current_state,
    load_partitioned_state,
    save_partitioned_state,
)


class PartitionedTaskStateTests(unittest.TestCase):
    def test_round_trip_keeps_metadata_plan_runtime_and_verification(self):
        with tempfile.TemporaryDirectory() as root:
            original = {
                "task_id": "task-123",
                "goal": "build an application",
                "status": "in_progress",
                "token_budget": 900000,
                "token_usage": {"input": 100, "output": 50},
                "steps": [
                    {"id": 1, "title": "Create API", "target_file": "api.py",
                     "verify": "python -m py_compile api.py", "attempts": 2,
                     "done": True, "last_error": None},
                    {"id": 2, "title": "Add tests", "target_file": "test_api.py",
                     "verify": "python -m unittest", "attempts": 0,
                     "done": False, "last_error": None},
                ],
                "verification": {"compile": {"passed": True}},
                "history": [{"event": "step_completed", "step_id": 1}],
            }
            save_partitioned_state(original, root)
            restored = load_partitioned_state("task-123", root)
            self.assertEqual(restored["goal"], original["goal"])
            self.assertEqual(restored["token_budget"], original["token_budget"])
            self.assertEqual(restored["steps"], original["steps"])
            self.assertEqual(restored["verification"], original["verification"])
            self.assertEqual(restored["history"][0]["event"], "step_completed")
            for filename in ("meta.json", "plan.json", "steps.json",
                             "verification.json", "history.jsonl"):
                self.assertTrue((Path(root) / "state" / "task-123" / filename).is_file())

    def test_legacy_state_is_migrated_and_remains_loadable(self):
        with tempfile.TemporaryDirectory() as root:
            legacy = {
                "task_id": "legacy-task",
                "goal": "continue old work",
                "status": "blocked",
                "steps": [{"id": 1, "title": "Existing", "target_file": "a.py",
                           "verify": "true", "attempts": 1, "done": False}],
                "history": [{"event": "blocked"}],
            }
            Path(root, "state.json").write_text(json.dumps(legacy), encoding="utf-8")
            restored = load_current_state(root)
            self.assertEqual(restored["task_id"], "legacy-task")
            self.assertEqual(load_partitioned_state("legacy-task", root)["status"], "blocked")
            self.assertEqual(json.loads(Path(root, "state", "current.json").read_text())["schema_version"], SCHEMA_VERSION)

    def test_plan_and_runtime_steps_are_physically_separated(self):
        with tempfile.TemporaryDirectory() as root:
            state = {
                "task_id": "separated-task",
                "steps": [{"id": 1, "title": "Build", "target_file": "app.py",
                           "verify": "true", "attempts": 3, "done": False,
                           "last_error": "retry"}],
            }
            save_partitioned_state(state, root)
            directory = Path(root, "state", "separated-task")
            plan = json.loads((directory / "plan.json").read_text())
            runtime = json.loads((directory / "steps.json").read_text())
            self.assertEqual(plan["steps"][0]["target_file"], "app.py")
            self.assertNotIn("attempts", plan["steps"][0])
            self.assertEqual(runtime["steps"][0]["attempts"], 3)
            self.assertNotIn("target_file", runtime["steps"][0])

    def test_missing_active_partition_fails_closed(self):
        with tempfile.TemporaryDirectory() as root:
            pointer = Path(root, "state", "current.json")
            pointer.parent.mkdir(parents=True)
            pointer.write_text(json.dumps({
                "schema_version": SCHEMA_VERSION, "task_id": "missing-task"
            }), encoding="utf-8")
            Path(root, "state.json").write_text(json.dumps({
                "task_id": "older-task", "steps": []
            }), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_current_state(root)

    def test_repeated_save_does_not_duplicate_history(self):
        with tempfile.TemporaryDirectory() as root:
            state = {"task_id": "repeat-task", "steps": [],
                     "history": [{"event": "started", "event_id": "event-1"}]}
            save_partitioned_state(state, root)
            save_partitioned_state(state, root)
            lines = Path(root, "state", "repeat-task", "history.jsonl").read_text().splitlines()
            self.assertEqual(len(lines), 1)

    def test_rejects_unsafe_task_ids(self):
        for task_id in ("../escape", "a/b", "/tmp/escape", ".."):
            with self.subTest(task_id=task_id), tempfile.TemporaryDirectory() as root:
                with self.assertRaises(ValueError):
                    save_partitioned_state({"task_id": task_id, "steps": []}, root)

    def test_rejects_unknown_schema_version(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root, "state", "versioned")
            directory.mkdir(parents=True)
            (directory / "meta.json").write_text(
                json.dumps({"schema_version": 999, "task_id": "versioned"}),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                load_partitioned_state("versioned", root)


if __name__ == "__main__":
    unittest.main()

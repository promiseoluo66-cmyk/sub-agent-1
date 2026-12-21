import json
import tempfile
import unittest
from pathlib import Path

from worker_recovery import reconcile_blocked_state

from task_state import (
    SCHEMA_VERSION,
    load_current_state,
    load_partitioned_state,
    load_task_state,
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


    def test_unversioned_partition_document_is_migrated_and_persisted(self):
        with tempfile.TemporaryDirectory() as root:
            state = {"task_id": "migration-task", "steps": []}
            save_partitioned_state(state, root)
            meta_path = Path(root, "state", "migration-task", "meta.json")
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            meta.pop("schema_version")
            meta_path.write_text(json.dumps(meta), encoding="utf-8")

            restored = load_partitioned_state("migration-task", root)

            self.assertEqual(restored["task_id"], "migration-task")
            migrated = json.loads(meta_path.read_text(encoding="utf-8"))
            self.assertEqual(migrated["schema_version"], SCHEMA_VERSION)

    def test_partitioned_blocked_recovery_preserves_verified_completed_steps(self):
        with tempfile.TemporaryDirectory() as root:
            state = {
                "task_id": "recover-partitioned",
                "status": "blocked",
                "blocked_reason": "interrupted after first deliverable",
                "steps": [
                    {"id": 1, "title": "Completed", "target_file": "src/one.py",
                     "verify": "verify-one", "attempts": 1, "done": True},
                    {"id": 2, "title": "Incomplete", "target_file": "src/two.py",
                     "verify": "verify-two", "attempts": 2, "done": False,
                     "last_error": "previous failure"},
                ],
                "history": [{"event": "step_completed", "step_id": 1,
                             "event_id": "completed-step-1"}],
            }
            save_partitioned_state(state, root)
            restored = load_current_state(root)

            verified = reconcile_blocked_state(
                restored,
                lambda command: (0, "verified") if command == "verify-one"
                else (1, "verification still fails"),
                file_exists=lambda path: True,
            )
            self.assertEqual(verified, [1])
            self.assertEqual(restored["status"], "in_progress")
            self.assertTrue(restored["steps"][0]["done"])
            self.assertFalse(restored["steps"][1]["done"])
            self.assertEqual(restored["steps"][1]["attempts"], 0)

            save_partitioned_state(restored, root)
            resumed = load_current_state(root)
            self.assertTrue(resumed["steps"][0]["done"])
            self.assertFalse(resumed["steps"][1]["done"])
            self.assertEqual(resumed["status"], "in_progress")
            self.assertEqual(
                sum(event.get("event") == "step_completed" for event in resumed["history"]),
                1,
            )

    def test_interrupted_execution_state_and_budget_survive_reload(self):
        with tempfile.TemporaryDirectory() as root:
            interrupted = {
                "task_id": "interrupted-task",
                "status": "in_progress",
                "max_llm_calls": 12,
                "llm_calls_used": 4,
                "token_budget": 50000,
                "reserved_tokens": 900,
                "usage_unavailable": True,
                "token_usage": {"input": 1200, "output": 800},
                "steps": [
                    {"id": 1, "title": "Finished", "target_file": "src/finished.py",
                     "verify": "true", "attempts": 1, "done": True},
                    {"id": 2, "title": "Interrupted", "target_file": "src/pending.py",
                     "verify": "true", "attempts": 1, "done": False,
                     "status": "running", "last_error": None},
                ],
                "history": [{"event": "llm_call_reserved", "event_id": "call-4"}],
            }
            save_partitioned_state(interrupted, root)

            resumed = load_current_state(root)

            self.assertEqual(resumed["llm_calls_used"], 4)
            self.assertEqual(resumed["reserved_tokens"], 900)
            self.assertEqual(resumed["token_usage"], {"input": 1200, "output": 800})
            self.assertTrue(resumed["usage_unavailable"])
            self.assertTrue(resumed["steps"][0]["done"])
            self.assertFalse(resumed["steps"][1]["done"])
            self.assertEqual(resumed["steps"][1]["attempts"], 1)
            self.assertEqual(resumed["steps"][1]["status"], "running")


    def test_explicit_task_load_ignores_another_tasks_active_pointer(self):
        with tempfile.TemporaryDirectory() as root:
            taskforge = {
                "task_id": "taskforge-25-step-acceptance-001",
                "goal": "resume TaskForge",
                "status": "blocked",
                "steps": [],
                "llm_calls_used": 1,
            }
            smoke = {
                "task_id": "planner-smoke-001",
                "goal": "unrelated smoke test",
                "status": "completed",
                "steps": [],
            }
            save_partitioned_state(taskforge, root)
            save_partitioned_state(smoke, root)

            restored = load_task_state(taskforge["task_id"], root)

            self.assertEqual(restored["task_id"], taskforge["task_id"])
            self.assertEqual(restored["goal"], "resume TaskForge")
            self.assertEqual(restored["status"], "blocked")
            self.assertEqual(restored["llm_calls_used"], 1)
            pointer = json.loads(
                Path(root, "state", "current.json").read_text(encoding="utf-8")
            )
            self.assertEqual(pointer["task_id"], "planner-smoke-001")

    def test_explicit_task_load_does_not_fall_back_to_unrelated_active_task(self):
        with tempfile.TemporaryDirectory() as root:
            save_partitioned_state({
                "task_id": "planner-smoke-001",
                "goal": "unrelated smoke test",
                "status": "completed",
                "steps": [],
            }, root)

            restored = load_task_state("taskforge-25-step-acceptance-001", root)

            self.assertIsNone(restored)

    def test_explicit_task_load_migrates_matching_legacy_checkpoint_only(self):
        with tempfile.TemporaryDirectory() as root:
            legacy = {
                "task_id": "legacy-task",
                "goal": "resume legacy task",
                "status": "blocked",
                "steps": [],
            }
            Path(root, "state.json").write_text(json.dumps(legacy), encoding="utf-8")

            restored = load_task_state("legacy-task", root)

            self.assertEqual(restored["task_id"], "legacy-task")
            self.assertEqual(load_partitioned_state("legacy-task", root)["status"], "blocked")


if __name__ == "__main__":
    unittest.main()

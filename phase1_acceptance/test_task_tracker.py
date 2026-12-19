"""Tests for the Phase 1 Task Tracker CLI.

Covers:
  * loading (missing file, malformed JSON, invalid task data)
  * add / complete / list operations
  * preservation of existing records
  * end-to-end CLI behaviour via subprocess
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import task_tracker  # noqa: E402

SCRIPT = os.path.join(HERE, "task_tracker.py")
SAMPLE_FILE = os.path.join(HERE, "sample_tasks.json")

# The module exposes a general TaskFileError for load problems and may also
# expose a dedicated ValidationError for rejected input.  Accept either so the
# tests stay aligned with whichever exception type the implementation uses.
_INPUT_ERRORS = (task_tracker.TaskFileError,)
_ValidationError = getattr(task_tracker, "ValidationError", None)
if _ValidationError is not None and not issubclass(_ValidationError, _INPUT_ERRORS):
    _INPUT_ERRORS = _INPUT_ERRORS + (_ValidationError,)


class TaskTrackerTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.temp_dir.name, "tasks.json")

    def tearDown(self):
        self.temp_dir.cleanup()

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    def write_json(self, value):
        with open(self.path, "w", encoding="utf-8") as handle:
            json.dump(value, handle)

    def write_raw(self, text):
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write(text)

    def read_json(self):
        with open(self.path, "r", encoding="utf-8") as handle:
            return json.load(handle)

    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, SCRIPT, "--file", self.path, *args],
            capture_output=True,
            text=True,
            check=False,
        )

    # ------------------------------------------------------------------
    # loading
    # ------------------------------------------------------------------
    def test_missing_file_is_empty(self):
        self.assertEqual(task_tracker.load_tasks(self.path), [])

    def test_empty_list_file_is_empty(self):
        self.write_json([])
        self.assertEqual(task_tracker.load_tasks(self.path), [])

    def test_sample_tasks_file_loads(self):
        if not os.path.exists(SAMPLE_FILE):
            self.skipTest("sample_tasks.json not present")
        tasks = task_tracker.load_tasks(SAMPLE_FILE)
        self.assertIsInstance(tasks, list)
        self.assertTrue(tasks, "sample_tasks.json should contain at least one task")
        for task in tasks:
            self.assertIsInstance(task["id"], int)
            self.assertIsInstance(task["title"], str)
            self.assertIsInstance(task["completed"], bool)

    # ------------------------------------------------------------------
    # malformed JSON
    # ------------------------------------------------------------------
    def test_malformed_json_has_useful_error(self):
        self.write_raw("{not json")
        with self.assertRaisesRegex(task_tracker.TaskFileError, "Malformed JSON"):
            task_tracker.load_tasks(self.path)

    def test_truncated_json_is_rejected(self):
        self.write_raw('[{"id": 1, "title": "Broken"')
        with self.assertRaises(task_tracker.TaskFileError):
            task_tracker.load_tasks(self.path)

    def test_json_object_instead_of_list_is_rejected(self):
        self.write_json({"id": 1, "title": "Not a list", "completed": False})
        with self.assertRaises(task_tracker.TaskFileError):
            task_tracker.load_tasks(self.path)

    # ------------------------------------------------------------------
    # invalid task data
    # ------------------------------------------------------------------
    def test_missing_required_field_is_rejected(self):
        self.write_json([{"id": 1, "title": "Missing status"}])
        with self.assertRaisesRegex(task_tracker.TaskFileError, "missing required"):
            task_tracker.load_tasks(self.path)

    def test_invalid_task_id_is_rejected(self):
        self.write_json([{"id": 0, "title": "Bad id", "completed": False}])
        with self.assertRaisesRegex(task_tracker.TaskFileError, "invalid id"):
            task_tracker.load_tasks(self.path)

    def test_non_integer_task_id_is_rejected(self):
        self.write_json([{"id": "one", "title": "Bad id", "completed": False}])
        with self.assertRaises(task_tracker.TaskFileError):
            task_tracker.load_tasks(self.path)

    def test_non_boolean_completed_is_rejected(self):
        self.write_json([{"id": 1, "title": "Bad status", "completed": "no"}])
        with self.assertRaises(task_tracker.TaskFileError):
            task_tracker.load_tasks(self.path)

    def test_empty_title_is_rejected(self):
        self.write_json([{"id": 1, "title": "   ", "completed": False}])
        with self.assertRaises(task_tracker.TaskFileError):
            task_tracker.load_tasks(self.path)

    def test_non_object_task_entry_is_rejected(self):
        self.write_json(["just a string"])
        with self.assertRaises(task_tracker.TaskFileError):
            task_tracker.load_tasks(self.path)

    def test_duplicate_ids_are_rejected(self):
        self.write_json([
            {"id": 1, "title": "First", "completed": False},
            {"id": 1, "title": "Duplicate", "completed": False},
        ])
        with self.assertRaises(task_tracker.TaskFileError):
            task_tracker.load_tasks(self.path)

    def test_empty_title_cannot_be_added(self):
        with self.assertRaises(_INPUT_ERRORS):
            task_tracker.add_task("   ", self.path)

    def test_empty_title_does_not_modify_file(self):
        self.write_json([{"id": 1, "title": "First", "completed": False}])
        with self.assertRaises(_INPUT_ERRORS):
            task_tracker.add_task("   ", self.path)
        self.assertEqual(self.read_json(), [{"id": 1, "title": "First", "completed": False}])

    # ------------------------------------------------------------------
    # add / complete / preservation
    # ------------------------------------------------------------------
    def test_add_preserves_existing_tasks_and_assigns_next_id(self):
        self.write_json([{"id": 1, "title": "Existing", "completed": False}])
        added = task_tracker.add_task("New task", self.path)
        tasks = task_tracker.load_tasks(self.path)
        self.assertEqual(added["id"], 2)
        self.assertEqual([item["title"] for item in tasks], ["Existing", "New task"])
        self.assertFalse(tasks[0]["completed"])
        self.assertFalse(tasks[1]["completed"])

    def test_add_uses_max_id_plus_one(self):
        self.write_json([
            {"id": 1, "title": "One", "completed": False},
            {"id": 5, "title": "Five", "completed": True},
        ])
        added = task_tracker.add_task("Six", self.path)
        self.assertEqual(added["id"], 6)
        self.assertEqual(len(self.read_json()), 3)

    def test_add_to_missing_file_creates_it(self):
        added = task_tracker.add_task("First", self.path)
        self.assertEqual(added["id"], 1)
        self.assertEqual([t["title"] for t in self.read_json()], ["First"])

    def test_complete_preserves_other_tasks(self):
        self.write_json([
            {"id": 1, "title": "First", "completed": False},
            {"id": 2, "title": "Second", "completed": False},
        ])
        task_tracker.complete_task(1, self.path)
        tasks = task_tracker.load_tasks(self.path)
        self.assertTrue(tasks[0]["completed"])
        self.assertFalse(tasks[1]["completed"])
        self.assertEqual(tasks[0]["title"], "First")
        self.assertEqual(tasks[1]["title"], "Second")

    def test_complete_is_idempotent(self):
        self.write_json([{"id": 1, "title": "First", "completed": False}])
        task_tracker.complete_task(1, self.path)
        task_tracker.complete_task(1, self.path)
        tasks = task_tracker.load_tasks(self.path)
        self.assertEqual(len(tasks), 1)
        self.assertTrue(tasks[0]["completed"])

    def test_completing_unknown_task_is_rejected(self):
        with self.assertRaises(task_tracker.TaskNotFoundError):
            task_tracker.complete_task(99, self.path)

    def test_unknown_task_does_not_modify_file(self):
        self.write_json([{"id": 1, "title": "First", "completed": False}])
        with self.assertRaises(task_tracker.TaskNotFoundError):
            task_tracker.complete_task(99, self.path)
        self.assertEqual(self.read_json(), [{"id": 1, "title": "First", "completed": False}])

    # ------------------------------------------------------------------
    # CLI
    # ------------------------------------------------------------------
    def test_cli_list_add_and_complete(self):
        self.write_json([{"id": 1, "title": "Initial", "completed": False}])

        listed = self.run_cli("list")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertIn("Initial", listed.stdout)

        added = self.run_cli("add", "CLI task")
        self.assertEqual(added.returncode, 0, added.stderr)

        completed = self.run_cli("complete", "1")
        self.assertEqual(completed.returncode, 0, completed.stderr)

        saved = task_tracker.load_tasks(self.path)
        self.assertEqual(len(saved), 2)
        self.assertTrue(saved[0]["completed"])
        self.assertEqual(saved[1]["title"], "CLI task")
        self.assertFalse(saved[1]["completed"])

    def test_cli_list_on_missing_file_succeeds(self):
        result = self.run_cli("list")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_cli_complete_unknown_task_fails(self):
        self.write_json([{"id": 1, "title": "Initial", "completed": False}])
        result = self.run_cli("complete", "99")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.read_json()[0]["completed"], False)

    def test_cli_malformed_json_fails_cleanly(self):
        self.write_raw("{not json")
        result = self.run_cli("list")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Malformed JSON", result.stderr)

    def test_cli_add_preserves_existing_records(self):
        self.write_json([{"id": 1, "title": "Initial", "completed": False}])
        result = self.run_cli("add", "Second")
        self.assertEqual(result.returncode, 0, result.stderr)
        saved = task_tracker.load_tasks(self.path)
        self.assertEqual([t["title"] for t in saved], ["Initial", "Second"])
        self.assertEqual(saved[0], {"id": 1, "title": "Initial", "completed": False})


if __name__ == "__main__":
    unittest.main()

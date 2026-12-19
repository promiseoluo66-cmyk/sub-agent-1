import json
import os
import subprocess
import sys
import tempfile
import unittest

import task_tracker


class TaskTrackerTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.temp_dir.name, "tasks.json")

    def tearDown(self):
        self.temp_dir.cleanup()

    def write_json(self, value):
        with open(self.path, "w", encoding="utf-8") as handle:
            json.dump(value, handle)

    def test_missing_file_is_empty(self):
        self.assertEqual(task_tracker.load_tasks(self.path), [])

    def test_add_preserves_existing_tasks_and_assigns_next_id(self):
        self.write_json([{"id": 1, "title": "Existing", "completed": False}])
        added = task_tracker.add_task("New task", self.path)
        tasks = task_tracker.load_tasks(self.path)
        self.assertEqual(added["id"], 2)
        self.assertEqual([item["title"] for item in tasks], ["Existing", "New task"])

    def test_complete_preserves_other_tasks(self):
        self.write_json([
            {"id": 1, "title": "First", "completed": False},
            {"id": 2, "title": "Second", "completed": False},
        ])
        task_tracker.complete_task(1, self.path)
        tasks = task_tracker.load_tasks(self.path)
        self.assertTrue(tasks[0]["completed"])
        self.assertFalse(tasks[1]["completed"])

    def test_malformed_json_has_useful_error(self):
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write("{not json")
        with self.assertRaisesRegex(task_tracker.TaskFileError, "Malformed JSON"):
            task_tracker.load_tasks(self.path)

    def test_missing_required_field_is_rejected(self):
        self.write_json([{"id": 1, "title": "Missing status"}])
        with self.assertRaisesRegex(task_tracker.TaskFileError, "missing required"):
            task_tracker.load_tasks(self.path)

    def test_invalid_task_id_is_rejected(self):
        self.write_json([{"id": 0, "title": "Bad id", "completed": False}])
        with self.assertRaisesRegex(task_tracker.TaskFileError, "invalid id"):
            task_tracker.load_tasks(self.path)

    def test_completing_unknown_task_is_rejected(self):
        with self.assertRaises(task_tracker.TaskNotFoundError):
            task_tracker.complete_task(99, self.path)

    def test_cli_list_add_and_complete(self):
        self.write_json([{"id": 1, "title": "Initial", "completed": False}])
        script = os.path.join(os.path.dirname(__file__), "task_tracker.py")

        listed = subprocess.run(
            [sys.executable, script, "--file", self.path, "list"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertIn("Initial", listed.stdout)

        added = subprocess.run(
            [sys.executable, script, "--file", self.path, "add", "CLI task"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(added.returncode, 0, added.stderr)

        completed = subprocess.run(
            [sys.executable, script, "--file", self.path, "complete", "1"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        saved = task_tracker.load_tasks(self.path)
        self.assertEqual(len(saved), 2)
        self.assertTrue(saved[0]["completed"])
        self.assertEqual(saved[1]["title"], "CLI task")


if __name__ == "__main__":
    unittest.main()

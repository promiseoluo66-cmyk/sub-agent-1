"""End-to-end tests for the task-list command-line interface."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CLI = Path(__file__).with_name("cli.py")


class CLITestCase(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.store = os.path.join(self.tmpdir.name, "tasks.json")

    def tearDown(self):
        self.tmpdir.cleanup()

    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, str(CLI), "--store", self.store, *args],
            text=True,
            capture_output=True,
            check=False,
        )

    def test_add_and_list_task(self):
        added = self.run_cli("add", "write integration tests")
        self.assertEqual(added.returncode, 0, added.stderr)
        self.assertIn("Added task 1", added.stdout)

        listed = self.run_cli("list")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertIn("[ ] 1: write integration tests", listed.stdout)

    def test_complete_updates_list_status(self):
        self.run_cli("add", "finish release")
        completed = self.run_cli("complete", "1")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("Completed task 1", completed.stdout)

        listed = self.run_cli("list")
        self.assertIn("[x] 1: finish release", listed.stdout)

    def test_pending_filter_hides_completed_tasks(self):
        self.run_cli("add", "done task")
        self.run_cli("add", "pending task")
        self.run_cli("complete", "1")

        listed = self.run_cli("list", "--pending")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertNotIn("done task", listed.stdout)
        self.assertIn("pending task", listed.stdout)

    def test_json_output_is_valid(self):
        self.run_cli("add", "json task")
        listed = self.run_cli("list", "--json")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        data = json.loads(listed.stdout)
        self.assertEqual(data[0]["title"], "json task")
        self.assertFalse(data[0]["done"])

    def test_non_integer_task_id_is_rejected(self):
        result = self.run_cli("complete", "not-an-integer")
        self.assertEqual(result.returncode, 2)
        self.assertIn("invalid int value", result.stderr)

    def test_unknown_task_returns_error(self):
        result = self.run_cli("complete", "999")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("No task with id 999", result.stderr)

    def test_malformed_store_returns_error(self):
        Path(self.store).write_text("{invalid json", encoding="utf-8")
        result = self.run_cli("list")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Malformed JSON", result.stderr)


if __name__ == "__main__":
    unittest.main()

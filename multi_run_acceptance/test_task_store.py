"""Unit tests for multi_run_acceptance.task_store."""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import task_store  # noqa: E402


class TaskStoreTestCase(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.store_path = os.path.join(self.tmpdir.name, "tasks.json")
        self.store = task_store.TaskStore(self.store_path)

    def tearDown(self):
        self.tmpdir.cleanup()

    # --- add ---------------------------------------------------------

    def test_add_returns_task_with_id_and_defaults(self):
        task = self.store.add("Write tests")
        self.assertEqual(task["id"], 1)
        self.assertEqual(task["title"], "Write tests")
        self.assertFalse(task["done"])
        self.assertIn("created_at", task)

    def test_add_increments_ids(self):
        first = self.store.add("one")
        second = self.store.add("two")
        self.assertEqual(first["id"], 1)
        self.assertEqual(second["id"], 2)

    def test_add_strips_whitespace(self):
        task = self.store.add("  padded title  ")
        self.assertEqual(task["title"], "padded title")

    def test_add_rejects_empty_title(self):
        with self.assertRaises(task_store.ValidationError):
            self.store.add("")

    def test_add_rejects_whitespace_only_title(self):
        with self.assertRaises(task_store.ValidationError):
            self.store.add("   ")

    def test_add_rejects_non_string_title(self):
        with self.assertRaises(task_store.ValidationError):
            self.store.add(None)
        with self.assertRaises(task_store.ValidationError):
            self.store.add(123)

    # --- list --------------------------------------------------------

    def test_list_empty_store(self):
        self.assertEqual(self.store.list(), [])

    def test_list_returns_all_tasks_in_order(self):
        self.store.add("one")
        self.store.add("two")
        titles = [t["title"] for t in self.store.list()]
        self.assertEqual(titles, ["one", "two"])

    def test_list_only_pending(self):
        self.store.add("one")
        self.store.add("two")
        self.store.complete(1)
        pending = self.store.list(include_done=False)
        self.assertEqual([t["title"] for t in pending], ["two"])

    # --- complete ----------------------------------------------------

    def test_complete_marks_task_done(self):
        task = self.store.add("finish me")
        completed = self.store.complete(task["id"])
        self.assertTrue(completed["done"])
        self.assertIn("completed_at", completed)

    def test_complete_unknown_id_raises(self):
        with self.assertRaises(task_store.TaskNotFoundError):
            self.store.complete(999)

    def test_complete_invalid_id_type_raises(self):
        with self.assertRaises(task_store.ValidationError):
            self.store.complete("not-an-id")

    def test_complete_twice_is_idempotent(self):
        task = self.store.add("twice")
        first = self.store.complete(task["id"])
        second = self.store.complete(task["id"])
        self.assertTrue(first["done"])
        self.assertTrue(second["done"])

    # --- persistence -------------------------------------------------

    def test_persistence_across_instances(self):
        self.store.add("persisted")
        reloaded = task_store.TaskStore(self.store_path)
        tasks = reloaded.list()
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["title"], "persisted")

    def test_completed_state_persists(self):
        task = self.store.add("done task")
        self.store.complete(task["id"])
        reloaded = task_store.TaskStore(self.store_path)
        self.assertTrue(reloaded.list()[0]["done"])

    def test_ids_continue_after_reload(self):
        self.store.add("one")
        reloaded = task_store.TaskStore(self.store_path)
        second = reloaded.add("two")
        self.assertEqual(second["id"], 2)

    def test_store_file_is_valid_json(self):
        self.store.add("json check")
        with open(self.store_path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        self.assertIsInstance(data, list)
        self.assertEqual(data[0]["title"], "json check")

    # --- malformed JSON ----------------------------------------------

    def test_malformed_json_raises_store_error(self):
        with open(self.store_path, "w", encoding="utf-8") as handle:
            handle.write("{not valid json")
        with self.assertRaises(task_store.StoreError):
            task_store.TaskStore(self.store_path).list()

    def test_non_list_json_raises_store_error(self):
        with open(self.store_path, "w", encoding="utf-8") as handle:
            json.dump({"unexpected": "object"}, handle)
        with self.assertRaises(task_store.StoreError):
            task_store.TaskStore(self.store_path).list()

    def test_malformed_task_entry_raises_store_error(self):
        with open(self.store_path, "w", encoding="utf-8") as handle:
            json.dump([{"id": 1}], handle)
        with self.assertRaises(task_store.StoreError):
            task_store.TaskStore(self.store_path).list()


if __name__ == "__main__":
    unittest.main()

import io
import json
import unittest

from b2_task_state import B2TaskState
from b2_workspace import WorkspaceError


class FakeB2:
    def __init__(self):
        self.objects = {}

    def put_object(self, Bucket, Key, Body, ContentType):
        self.objects[(Bucket, Key)] = bytes(Body)
        return {}

    def get_object(self, Bucket, Key):
        value = self.objects.get((Bucket, Key))
        if value is None:
            error = KeyError(Key)
            error.response = {
                "Error": {"Code": "NoSuchKey"},
                "ResponseMetadata": {"HTTPStatusCode": 404},
            }
            raise error
        return {"Body": io.BytesIO(value)}


class B2TaskStateTests(unittest.TestCase):
    def setUp(self):
        self.client = FakeB2()
        self.store = B2TaskState(self.client, "private-bucket", "project-1")

    def snapshot(self, task_id="task-1"):
        return {
            "task_id": task_id,
            "project_id": "project-1",
            "status": "in_progress",
            "steps": [{"id": 1, "done": True}, {"id": 2, "done": False}],
            "llm_calls_used": 4,
            "history": [{"event": "step_completed", "step_id": 1}],
        }

    def test_round_trip_and_active_pointer(self):
        original = self.snapshot()
        self.store.save(original)
        self.assertEqual(self.store.load_task("task-1"), original)
        self.assertEqual(self.store.load_current(), original)

    def test_tasks_are_isolated(self):
        first = self.snapshot("task-1")
        second = self.snapshot("task-2")
        self.store.save(first)
        self.store.save(second)
        self.assertEqual(self.store.load_task("task-1"), first)
        self.assertEqual(self.store.load_task("task-2"), second)
        self.assertEqual(self.store.load_current(), second)

    def test_missing_task_returns_none(self):
        self.assertIsNone(self.store.load_task("not-created"))

    def test_interrupted_checkpoint_preserves_completed_steps_and_budget(self):
        original = self.snapshot()
        self.store.save(original)
        resumed = self.store.load_task("task-1")
        self.assertEqual([s["done"] for s in resumed["steps"]], [True, False])
        self.assertEqual(resumed["llm_calls_used"], 4)
        self.assertEqual(resumed["history"], original["history"])

    def test_snapshot_digest_is_verified(self):
        self.store.save(self.snapshot())
        pointer_key = self.store.current_key
        pointer = json.loads(self.client.objects[("private-bucket", pointer_key)])
        snapshot_key = pointer["snapshot_key"]
        self.client.objects[("private-bucket", snapshot_key)] = b'{"task_id":"task-1"}'
        with self.assertRaises(WorkspaceError):
            self.store.load_current()

    def test_rejects_cross_project_snapshot(self):
        bad = self.snapshot()
        bad["project_id"] = "other-project"
        with self.assertRaises(WorkspaceError):
            self.store.save(bad)

    def test_rejects_unsafe_task_ids(self):
        with self.assertRaises(WorkspaceError):
            self.store.load_task("../other-project")


if __name__ == "__main__":
    unittest.main()

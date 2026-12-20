import json
import tempfile
import unittest
from pathlib import Path

from worker_safety import atomic_write_json, atomic_write_text, stable_report_id, validate_relative_target


class WorkerSafetyTests(unittest.TestCase):
    def test_accepts_nested_relative_path(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(validate_relative_target("src/module.py", root), "src/module.py")

    def test_rejects_absolute_traversal_windows_and_empty_segments(self):
        bad_paths = [
            "../escape.py",
            "src/../../escape.py",
            "/tmp/escape.py",
            "..\\escape.py",
            "C:\\temp\\escape.py",
            "src//module.py",
            "./module.py",
        ]
        with tempfile.TemporaryDirectory() as root:
            for path in bad_paths:
                with self.subTest(path=path):
                    with self.assertRaises(ValueError):
                        validate_relative_target(path, root)

    def test_rejects_symlink_escape(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as outside:
            link = Path(root) / "linked"
            try:
                link.symlink_to(outside, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks unavailable")
            with self.assertRaises(ValueError):
                validate_relative_target("linked/payload.py", root)

    def test_atomic_json_write_produces_complete_document(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "state.json"
            atomic_write_json(path, {"status": "in_progress", "steps": [1, 2]})
            self.assertEqual(
                json.loads(path.read_text(encoding="utf-8")),
                {"status": "in_progress", "steps": [1, 2]},
            )
            self.assertEqual(list(Path(root).glob("*.tmp")), [])

    def test_failed_serialization_preserves_previous_state(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "state.json"
            path.write_text('{"status": "completed"}', encoding="utf-8")
            with self.assertRaises(TypeError):
                atomic_write_json(path, {"unsafe": object()})
            self.assertEqual(
                json.loads(path.read_text(encoding="utf-8")),
                {"status": "completed"},
            )
            self.assertEqual(list(Path(root).glob("*.tmp")), [])

    def test_atomic_text_write_replaces_complete_file(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(atomic_write_text("src/output.txt", "complete\\n", root), "src/output.txt")
            self.assertEqual((Path(root) / "src/output.txt").read_text(encoding="utf-8"), "complete\\n")
            self.assertEqual(list((Path(root) / "src").glob("*.tmp")), [])

    def test_atomic_text_write_rejects_symlink_escape(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as outside:
            link = Path(root) / "linked"
            try:
                link.symlink_to(outside, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks unavailable")
            with self.assertRaises(ValueError):
                atomic_write_text("linked/payload.txt", "unsafe", root)

    def test_report_id_is_stable_and_ignores_commit_sha(self):
        payload = {
            "task_id": "task-1",
            "status": "completed",
            "steps_done": 3,
            "steps_total": 3,
            "summary": "all done",
            "errors": [],
            "head_sha": "abc",
        }
        first = stable_report_id(payload)
        payload["head_sha"] = "def"
        self.assertEqual(first, stable_report_id(payload))
        payload["status"] = "blocked"
        self.assertNotEqual(first, stable_report_id(payload))


if __name__ == "__main__":
    unittest.main()

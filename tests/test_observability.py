import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from observability import build_step_metrics, emit_event, redact, write_task_artifacts


class ObservabilityTests(unittest.TestCase):
    def test_redacts_sensitive_keys_and_inline_credentials(self):
        value = redact({
            "api_key": "do-not-export",
            "message": "Authorization: Bearer abc123",
            "nested": [{"access_token": "secret-value"}],
        })
        serialized = json.dumps(value)
        self.assertNotIn("do-not-export", serialized)
        self.assertNotIn("abc123", serialized)
        self.assertNotIn("secret-value", serialized)
        self.assertIn("[REDACTED]", serialized)
        self.assertEqual(redact({"token_usage": {"input": 3}}), {"token_usage": {"input": 3}})

    def test_step_metrics_include_status_attempts_and_duration(self):
        result = build_step_metrics([
            {"id": 1, "done": True, "attempts": 2, "duration_seconds": 3.25},
            {"id": 2, "status": "failed", "attempts": 1, "last_error": "verify failed"},
        ])
        self.assertEqual(result["steps_total"], 2)
        self.assertEqual(result["steps_done"], 1)
        self.assertEqual(result["steps_failed"], 1)
        self.assertEqual(result["steps"][0]["duration_seconds"], 3.25)

    def test_artifact_bundle_contains_reports_metrics_and_redacted_full_history(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            task_id = "task-123456"
            history = root / "state" / task_id / "history.jsonl"
            history.parent.mkdir(parents=True)
            history.write_text(
                json.dumps({"event": "recovered", "access_token": "must-not-leak"}) + "\n",
                encoding="utf-8",
            )
            state = {
                "task_id": task_id,
                "status": "blocked",
                "started_at": "2026-12-20T00:00:00Z",
                "blocked_reason": "verification failed",
                "steps": [{"id": 1, "status": "failed", "attempts": 2, "duration_seconds": 4.5}],
                "history": [],
                "coherence_report": {"passed": False},
                "verification_report": {"status": "failed"},
            }
            with patch.dict(os.environ, {"OBSERVABILITY_DIR": str(root / "artifacts")}):
                artifact_dir = write_task_artifacts(state, {"status": "blocked"}, root)
            self.assertTrue((artifact_dir / "report.json").is_file())
            self.assertTrue((artifact_dir / "execution.json").is_file())
            self.assertTrue((artifact_dir / "coherence-report.json").is_file())
            self.assertTrue((artifact_dir / "verification-report.json").is_file())
            exported_history = (artifact_dir / "task-history.jsonl").read_text(encoding="utf-8")
            self.assertIn("recovered", exported_history)
            self.assertNotIn("must-not-leak", exported_history)
            metrics = json.loads((artifact_dir / "execution.json").read_text(encoding="utf-8"))["metrics"]
            self.assertEqual(metrics["steps_failed"], 1)

    def test_event_writes_structured_jsonl_and_stdout_safe_record(self):
        with tempfile.TemporaryDirectory() as temporary:
            with patch.dict(os.environ, {"OBSERVABILITY_DIR": temporary}):
                record = emit_event("test_event", "task-123456", api_key="hidden")
            self.assertEqual(record["event"], "test_event")
            event_file = Path(temporary) / "task-123456" / "events.jsonl"
            stored = json.loads(event_file.read_text(encoding="utf-8").splitlines()[0])
            self.assertEqual(stored["api_key"], "[REDACTED]")


if __name__ == "__main__":
    unittest.main()

import re
import unittest
import uuid

from worker_reporting import build_report_payload


class MainBossReportContractTests(unittest.TestCase):
    def _state(self, status):
        return {
            "task_id": str(uuid.uuid4()),
            "status": status,
            "blocked_reason": "verification failed" if status == "blocked" else None,
            "steps": [{"id": 1, "done": True}, {"id": 2, "done": False}],
        }

    def _assert_main_boss_accepts_shape(self, payload):
        # GitHub repository_dispatch permits at most ten client_payload properties.
        self.assertLessEqual(len(payload), 10)
        agent_id = str(payload.get("agent_id", "")).strip()
        agents = {"1": "sub-agent-1"}
        expected_repo = agents.get(agent_id)
        self.assertIsNotNone(expected_repo)
        self.assertEqual(payload["source_repo"].lower(),
                         f"promiseoluo66-cmyk/{expected_repo}".lower())
        self.assertRegex(payload["task_id"], r"^[A-Za-z0-9-]{8,80}$")
        self.assertIn(payload["status"], {"completed", "blocked"})
        for field in ("steps_done", "steps_total"):
            self.assertIsInstance(payload[field], int)
            self.assertGreaterEqual(payload[field], 0)
        self.assertLessEqual(payload["steps_done"], payload["steps_total"])
        self.assertIsInstance(payload["details"], dict)

    def test_completed_report_matches_compact_main_boss_contract(self):
        payload = build_report_payload(
            self._state("completed"), "1", "promiseoluo66-cmyk/sub-agent-1",
            "a" * 40,
        )
        self._assert_main_boss_accepts_shape(payload)
        self.assertEqual(payload["steps_done"], 1)
        self.assertEqual(payload["steps_total"], 2)
        self.assertEqual(payload["errors"], [])
        self.assertRegex(payload["details"]["report_id"], r"^[0-9a-f]{64}$")
        self.assertEqual(payload["details"]["head_sha"], "a" * 40)

    def test_blocked_report_matches_compact_main_boss_contract(self):
        payload = build_report_payload(
            self._state("blocked"), "1", "promiseoluo66-cmyk/sub-agent-1",
            "b" * 40,
        )
        self._assert_main_boss_accepts_shape(payload)
        self.assertEqual(payload["errors"], ["verification failed"])

    def test_report_preserves_b2_workspace_identity_and_backend(self):
        state = self._state("completed")
        state["project_id"] = "project-123"
        state["workspace_backend"] = "backblaze_b2"
        payload = build_report_payload(
            state, "1", "promiseoluo66-cmyk/sub-agent-1", "c" * 40
        )
        self.assertEqual(payload["project_id"], "project-123")
        self.assertEqual(payload["details"]["workspace_backend"], "backblaze_b2")

    def test_report_preserves_legacy_backend_diagnostics(self):
        state = self._state("blocked")
        state["project_id"] = "project-123"
        state["workspace_backend"] = "unavailable"
        payload = build_report_payload(
            state, "1", "promiseoluo66-cmyk/sub-agent-1", "d" * 40
        )
        self.assertEqual(payload["details"]["workspace_backend"], "unavailable")

    def test_report_identity_is_stable_across_checkpoint_commits(self):
        state = self._state("completed")
        first = build_report_payload(
            state, "1", "promiseoluo66-cmyk/sub-agent-1", "a" * 40
        )
        second = build_report_payload(
            state, "1", "promiseoluo66-cmyk/sub-agent-1", "b" * 40
        )
        self.assertEqual(first["details"]["report_id"], second["details"]["report_id"])

    def test_non_terminal_state_cannot_be_reported(self):
        with self.assertRaises(ValueError):
            build_report_payload(
                self._state("in_progress"), "1",
                "promiseoluo66-cmyk/sub-agent-1", "a" * 40,
            )


if __name__ == "__main__":
    unittest.main()

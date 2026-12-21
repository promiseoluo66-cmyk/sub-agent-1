import re
import unittest
from pathlib import Path


class WorkflowRuntimeContractTests(unittest.TestCase):
    def test_agent_job_and_each_long_running_step_are_bounded(self):
        workflow = Path(".github/workflows/agent.yml").read_text(encoding="utf-8")
        self.assertRegex(workflow, r"(?m)^    timeout-minutes: 120$")
        expected = {
            "actions/checkout@v5": 5,
            "actions/setup-python@v5": 5,
            "Install tools": 10,
            "Configure git identity": 2,
            "Run worker": 80,
            "Commit state (always)": 5,
            "Upload observability bundle": 5,
            "Finalize report metadata": 2,
            "Continue loop": 5,
            "Report to boss": 5,
        }
        for label, timeout in expected.items():
            with self.subTest(step=label):
                pattern = (
                    r"- (?:uses: " + re.escape(label) + r"|name: " + re.escape(label) +
                    r")\n(?:(?!\n      - ).)*?timeout-minutes: " + str(timeout)
                )
                self.assertRegex(workflow, pattern)

    def test_worker_budget_leaves_time_for_setup_and_finalization(self):
        workflow = Path(".github/workflows/agent.yml").read_text(encoding="utf-8")
        self.assertIn("MAX_RUN_SECONDS: '4500'", workflow)
        # Longest path: setup (22m) + worker (80m) + state/artifact/finalize/dispatch (17m).
        self.assertLessEqual(5 + 5 + 10 + 2 + 80 + 5 + 5 + 2 + 5, 120)

    def test_install_network_operations_have_explicit_bounds(self):
        workflow = Path(".github/workflows/agent.yml").read_text(encoding="utf-8")
        self.assertIn("--timeout 30 --retries 1", workflow)
        self.assertIn("--connect-timeout 10 --max-time 60", workflow)


if __name__ == "__main__":
    unittest.main()

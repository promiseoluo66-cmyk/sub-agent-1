import unittest
from pathlib import Path


class WorkflowContractTests(unittest.TestCase):
    def test_worker_runs_remain_serial_and_step_limit_is_unchanged(self):
        workflow = Path(".github/workflows/agent.yml").read_text(encoding="utf-8")
        self.assertIn("group: sub-agent-" + "$" + "{{ github.repository }}", workflow)
        self.assertIn("cancel-in-progress: false", workflow)
        self.assertIn('MAX_STEPS_PER_RUN: "2"', workflow)

    def test_final_report_uses_a_real_multiline_output_delimiter(self):
        workflow = Path(".github/workflows/agent.yml").read_text(encoding="utf-8")
        self.assertIn('delimiter = "REPORT_" + uuid.uuid4().hex', workflow)
        self.assertIn(r'output.write(f"report_payload<<{delimiter}\n")', workflow)
        self.assertIn(r'output.write(serialized + "\n")', workflow)
        self.assertNotIn(r'output.write(f"report_payload<<{delimiter}\\n")', workflow)


if __name__ == "__main__":
    unittest.main()

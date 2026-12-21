import unittest
from pathlib import Path


class WorkflowContractTests(unittest.TestCase):
    def test_worker_runs_remain_serial_with_task_scoped_step_override(self):
        workflow = Path(".github/workflows/agent.yml").read_text(encoding="utf-8")
        self.assertIn("group: sub-agent-" + "$" + "{{ github.repository }}", workflow)
        self.assertIn("cancel-in-progress: false", workflow)
        self.assertIn("PRE_RUN_TEST_TASK_ID: ${{ vars.PRE_RUN_TEST_TASK_ID || '' }}", workflow)
        self.assertIn("PRE_RUN_TEST_MAX_STEPS_PER_RUN: ${{ vars.PRE_RUN_TEST_MAX_STEPS_PER_RUN || '2' }}", workflow)
        self.assertNotRegex(workflow, r"(?m)^\\s+MAX_STEPS_PER_RUN:")
        preflight_runtime = Path("worker_loop.py").read_text(encoding="utf-8")
        self.assertIn("resolve_max_steps_per_run(", preflight_runtime)
        preflight = Path("worker_preflight.py").read_text(encoding="utf-8")
        self.assertIn("DEFAULT_MAX_STEPS_PER_RUN = 2", preflight)
        self.assertIn("MAX_STEPS_PER_RUN = 5", preflight)

    def test_project_files_use_b2_and_git_commits_only_task_state(self):
        workflow = Path(".github/workflows/agent.yml").read_text(encoding="utf-8")
        self.assertIn("pip install requests openai boto3", workflow)
        self.assertIn("B2_ENDPOINT: https://s3.us-east-005.backblazeb2.com", workflow)
        self.assertIn("B2_BUCKET: mainboss-workspaces", workflow)
        self.assertIn("B2_REGION: us-east-005", workflow)
        for secret in ("B2_ACCESS_KEY_ID", "B2_SECRET_ACCESS_KEY"):
            self.assertIn(f"{secret}: ${{{{ secrets.{secret} }}}}", workflow)
        self.assertIn("git add -- state.json state/", workflow)
        self.assertNotIn("git add -A", workflow)
        self.assertIn("PROJECT_ID: ${{ github.event.client_payload.project_id || '' }}", workflow)
        self.assertIn('"project_id": state.get("project_id")', Path("worker_loop.py").read_text(encoding="utf-8"))

    def test_final_report_uses_a_real_multiline_output_delimiter(self):
        workflow = Path(".github/workflows/agent.yml").read_text(encoding="utf-8")
        self.assertIn('delimiter = "REPORT_" + uuid.uuid4().hex', workflow)
        self.assertIn(r'output.write(f"report_payload<<{delimiter}\n")', workflow)
        self.assertIn(r'output.write(serialized + "\n")', workflow)
        self.assertNotIn(r'output.write(f"report_payload<<{delimiter}\\n")', workflow)


if __name__ == "__main__":
    unittest.main()

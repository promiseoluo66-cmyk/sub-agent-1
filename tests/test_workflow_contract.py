import unittest
from pathlib import Path


class WorkflowContractTests(unittest.TestCase):
    def test_worker_runs_remain_serial_with_task_scoped_step_override(self):
        workflow = Path(".github/workflows/agent.yml").read_text(encoding="utf-8")
        self.assertIn("group: sub-agent-" + "$" + "{{ github.repository }}", workflow)
        self.assertIn("cancel-in-progress: false", workflow)
        self.assertIn("PRE_RUN_TEST_TASK_ID: ${{ vars.PRE_RUN_TEST_TASK_ID || '' }}", workflow)
        self.assertIn("PRE_RUN_TEST_MAX_STEPS_PER_RUN: ${{ vars.PRE_RUN_TEST_MAX_STEPS_PER_RUN || '2' }}", workflow)
        self.assertNotRegex(workflow, r"(?m)^\s+MAX_STEPS_PER_RUN:")
        preflight_runtime = Path("worker_loop.py").read_text(encoding="utf-8")
        self.assertIn("resolve_max_steps_per_run(", preflight_runtime)
        preflight = Path("worker_preflight.py").read_text(encoding="utf-8")
        self.assertIn("DEFAULT_MAX_STEPS_PER_RUN = 2", preflight)
        self.assertIn("MAX_STEPS_PER_RUN = 5", preflight)

    def test_manual_dispatch_supports_a_single_budgeted_initial_task(self):
        workflow = Path(".github/workflows/agent.yml").read_text(encoding="utf-8")
        self.assertIn("- run_task", workflow)
        self.assertIn("- resume_blocked", workflow)
        self.assertIn('default: "1000000"', workflow)
        self.assertIn('default: "60"', workflow)
        self.assertIn("TASK: ${{ github.event.client_payload.task || inputs.task || '' }}", workflow)
        self.assertIn("PROJECT_ID: ${{ github.event.client_payload.project_id || inputs.project_id || '' }}", workflow)
        self.assertIn("MAX_TOKENS: ${{ github.event.client_payload.max_tokens || inputs.max_tokens || '3000000' }}", workflow)
        self.assertIn("MAX_LLM_CALLS: ${{ github.event.client_payload.max_llm_calls || inputs.max_llm_calls || '60' }}", workflow)
        self.assertIn("if state.get(\"task_id\") == TASK_ID:", Path("worker_loop.py").read_text(encoding="utf-8"))
        self.assertIn("ignoring duplicate run_task for terminal task", Path("worker_loop.py").read_text(encoding="utf-8"))

    def test_project_files_and_private_task_checkpoints_use_b2(self):
        workflow = Path(".github/workflows/agent.yml").read_text(encoding="utf-8")
        self.assertIn("requests openai boto3 pytest", workflow)
        self.assertIn("--timeout 30 --retries 1", workflow)
        self.assertIn("B2_ENDPOINT: https://s3.us-east-005.backblazeb2.com", workflow)
        self.assertIn("B2_BUCKET: mainboss-workspaces", workflow)
        self.assertIn("B2_REGION: us-east-005", workflow)
        for secret in ("B2_ACCESS_KEY_ID", "B2_SECRET_ACCESS_KEY"):
            self.assertIn(f"{secret}: ${{{{ secrets.{secret} }}}}", workflow)
        self.assertNotIn("git add -- state.json state/", workflow)
        self.assertNotIn("git push", workflow)
        self.assertIn("contents: read", workflow)
        self.assertIn("state.json", Path(".gitignore").read_text(encoding="utf-8"))
        self.assertIn("state/", Path(".gitignore").read_text(encoding="utf-8"))
        checkpoint_store = Path("b2_task_state.py").read_text(encoding="utf-8")
        self.assertIn("def load_task(", checkpoint_store)
        self.assertIn("def load_current(", checkpoint_store)
        self.assertIn("def save(", checkpoint_store)
        self.assertIn("sha256", checkpoint_store)
        self.assertIn("task_state_store().save(state)", Path("worker_loop.py").read_text(encoding="utf-8"))
        self.assertIn("PROJECT_ID: ${{ github.event.client_payload.project_id || inputs.project_id || '' }}", workflow)
        worker = Path("worker_loop.py").read_text(encoding="utf-8")
        budgets = Path("task_budgets.py").read_text(encoding="utf-8")
        self.assertIn("build_continuation_payload", worker)
        self.assertIn('"project_id": state.get("project_id")', budgets)
        self.assertGreaterEqual(worker.count("build_continuation_payload(state)"), 3)

    def test_final_report_uses_a_real_multiline_output_delimiter(self):
        workflow = Path(".github/workflows/agent.yml").read_text(encoding="utf-8")
        self.assertIn('delimiter = "REPORT_" + uuid.uuid4().hex', workflow)
        self.assertIn(r'output.write(f"report_payload<<{delimiter}\n")', workflow)
        self.assertIn(r'output.write(serialized + "\n")', workflow)
        self.assertNotIn(r'output.write(f"report_payload<<{delimiter}\\n")', workflow)


if __name__ == "__main__":
    unittest.main()

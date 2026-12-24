"""End-to-end worker continuation test using a B2-backed checkpoint.

The test executes worker_loop.main() with a fake B2 store. It deliberately makes
planner/builder calls fail so the test proves a fully checkpointed continuation
does not spend LLM calls or consult runner-local/Git-tracked state.
"""
import datetime
import importlib
import os
import sys
import types
import unittest
from unittest.mock import patch

# worker_loop reads its required environment at import time. No real credentials
# are used; all external execution is mocked below.
for key, value in {
    "LLM_API_KEY": "unit-test-placeholder",
    "GH_PAT": "unit-test-placeholder",
    "REPO_OWNER": "unit-test-owner",
    "GITHUB_REPOSITORY": "unit-test-owner/sub-agent-1",
}.items():
    os.environ.setdefault(key, value)

if importlib.util.find_spec("openai") is None:
    openai_stub = types.ModuleType("openai")

    class StubOpenAI:
        def __init__(self, *args, **kwargs):
            pass

    openai_stub.OpenAI = StubOpenAI
    sys.modules["openai"] = openai_stub

worker_loop = importlib.import_module("worker_loop")


class FakeB2TaskState:
    def __init__(self, snapshot):
        self.snapshot = snapshot
        self.loaded_task_ids = []
        self.load_current_calls = 0

    def load_task(self, task_id):
        self.loaded_task_ids.append(task_id)
        return self.snapshot

    def load_current(self):
        self.load_current_calls += 1
        raise AssertionError("continue_loop must load its explicit task from B2")


class WorkerB2ContinuationTests(unittest.TestCase):
    def test_continue_loop_resumes_b2_checkpoint_without_local_state_or_llm_calls(self):
        task_id = "b2-continue-loop-no-llm"
        now = datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")
        checkpoint = {
            "task_id": task_id,
            "project_id": "b2-recovery-test-project",
            "goal": "A completed task checkpoint used to test the real continuation path.",
            "status": "in_progress",
            "last_updated": now,
            "max_total_hours": 12,
            "max_steps_per_run": 5,
            "max_step_retries": 2,
            "max_total_steps": 120,
            "total_steps_executed": 1,
            "token_budget": 100000,
            "max_llm_calls": 10,
            "llm_calls_used": 2,
            "token_usage": {"input": 120, "output": 80},
            "history": [{"event": "step_completed", "step_id": 1}],
            "steps": [{
                "id": 1,
                "title": "Already completed deliverable",
                "target_file": "src/already-complete.py",
                "verify": "python -m py_compile src/already-complete.py",
                "done": True,
                "status": "completed",
                "attempts": 1,
            }],
        }
        store = FakeB2TaskState(checkpoint)

        with (
            patch.object(worker_loop, "EVENT", "continue_loop"),
            patch.object(worker_loop, "TASK_ID", task_id),
            patch.object(worker_loop, "PROJECT_ID", checkpoint["project_id"]),
            patch.object(worker_loop, "_TASK_STATE_STORE", None),
            patch.object(worker_loop.B2TaskState, "from_env", return_value=store) as from_env,
            patch.object(worker_loop, "initialize_workspace") as initialize_workspace,
            patch.object(worker_loop, "planner", side_effect=AssertionError("unexpected planner LLM call")) as planner,
            patch.object(worker_loop, "builder", side_effect=AssertionError("unexpected builder LLM call")) as builder,
            patch.object(worker_loop, "done_commands", return_value=[]),
            patch.object(worker_loop, "check_coherence", return_value={
                "passed": True,
                "summary": {"errors": 0, "warnings": 0},
                "findings": [],
            }),
            patch.object(worker_loop, "run_verification", return_value={
                "status": "passed",
                "results": [],
            }),
            patch.object(worker_loop, "save_state"),
            patch.object(worker_loop, "emit_report") as emit_report,
        ):
            worker_loop.main()

        from_env.assert_called_once_with(checkpoint["project_id"])
        self.assertEqual(store.loaded_task_ids, [task_id])
        self.assertEqual(store.load_current_calls, 0)
        initialize_workspace.assert_called_once()
        planner.assert_not_called()
        builder.assert_not_called()
        emit_report.assert_called_once_with(checkpoint)
        self.assertEqual(checkpoint["status"], "completed")
        self.assertEqual(checkpoint["llm_calls_used"], 2)


if __name__ == "__main__":
    unittest.main()

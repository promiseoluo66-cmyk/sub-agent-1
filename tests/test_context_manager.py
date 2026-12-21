import json
import tempfile
import unittest
from pathlib import Path

from task_state import load_current_state, save_partitioned_state

from context_manager import (
    build_planner_context,
    build_step_context,
    relevant_history,
    rolling_summary,
    repository_inventory,
    select_relevant_files,
)


class ContextManagementTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "src").mkdir()
        (self.root / "tests").mkdir()
        (self.root / "src" / "service.py").write_text(
            "from src.models import User\n\ndef run():\n    return User()\n",
            encoding="utf-8",
        )
        (self.root / "src" / "models.py").write_text(
            "class User:\n    pass\n", encoding="utf-8"
        )
        (self.root / "src" / "unrelated.py").write_text(
            "class Unrelated:\n    pass\n", encoding="utf-8"
        )
        (self.root / "README.md").write_text(
            "# Project\nExisting public interfaces.\n", encoding="utf-8"
        )
        (self.root / ".env").write_text("SECRET=do-not-load", encoding="utf-8")

    def tearDown(self):
        self.temp.cleanup()

    def base_state(self, **overrides):
        state = {
            "task_id": "context-task",
            "goal": "Build a service with a stable User model",
            "status": "in_progress",
            "steps": [
                {"id": 1, "title": "Create User model",
                 "target_file": "src/models.py", "done": True},
                {"id": 2, "title": "Build service", "target_file": "src/service.py",
                 "done": False},
            ],
            "history": [
                {"event": "step_completed", "step_id": 1, "file": "src/models.py"},
                {"event": "retry", "step_id": 2, "file": "src/service.py"},
                {"event": "unrelated", "step_id": 99, "file": "docs/other.md"},
            ],
            "context_limits": {
                "max_context_tokens": 12000,
                "max_context_chars": 48000,
                "max_file_chars": 12000,
                "max_total_file_chars": 24000,
                "max_history_events": 8,
                "max_summary_chars": 6000,
                "max_inventory_files": 250,
            },
        }
        state.update(overrides)
        return state

    def test_selects_target_and_imported_module_not_unrelated_file(self):
        state = self.base_state()
        step = state["steps"][1]
        files = select_relevant_files(state, step, self.root)
        paths = {item["path"] for item in files}
        self.assertIn("src/service.py", paths)
        self.assertIn("src/models.py", paths)
        self.assertNotIn("src/unrelated.py", paths)
        self.assertNotIn(".env", paths)

    def test_declared_dependencies_and_context_files_are_included(self):
        (self.root / "src" / "contract.py").write_text("class Contract: pass", encoding="utf-8")
        state = self.base_state()
        state["steps"][1]["depends_on"] = [1]
        state["steps"][1]["context_files"] = ["src/contract.py"]
        paths = {
            item["path"] for item in
            select_relevant_files(state, state["steps"][1], self.root)
        }
        self.assertIn("src/models.py", paths)
        self.assertIn("src/contract.py", paths)

    def test_dependency_cache_invalidates_when_dependency_content_changes(self):
        state = self.base_state()
        step = state["steps"][1]
        step["depends_on"] = [1]
        first = select_relevant_files(state, step, self.root)
        first_dependency = next(item for item in first if item["path"] == "src/models.py")
        self.assertIn("class User", first_dependency["content"])

        (self.root / "src" / "models.py").write_text(
            "class User:\\n    name = 'updated dependency contract'\\n",
            encoding="utf-8",
        )
        second = select_relevant_files(state, step, self.root)
        second_dependency = next(item for item in second if item["path"] == "src/models.py")
        self.assertIn("updated dependency contract", second_dependency["content"])
        self.assertNotEqual(first_dependency["content"], second_dependency["content"])

    def test_summary_is_rebuilt_without_recursive_growth_and_keeps_progress(self):
        state = self.base_state()
        summary1 = rolling_summary(state)
        state["context_summary"] = summary1
        summary2 = rolling_summary(state)
        self.assertEqual(summary1, summary2)
        self.assertIn("Create User model", summary2)
        self.assertIn("Build service", summary2)

    def test_relevant_history_prefers_matching_step_events(self):
        state = self.base_state()
        selected = relevant_history(state, state["steps"][1], max_events=2)
        self.assertTrue(any(item.get("step_id") == 2 for item in selected))
        self.assertFalse(any(item.get("step_id") == 99 for item in selected))

    def test_builder_context_is_bounded_and_metrics_persist_in_state(self):
        state = self.base_state()
        encoded = build_step_context(state, state["steps"][1], self.root)
        payload = json.loads(encoded)
        self.assertLessEqual(len(encoded), state["context_limits"]["max_context_chars"])
        self.assertLessEqual(
            state["context_metrics"]["estimated_context_tokens"],
            state["context_limits"]["max_context_tokens"],
        )
        self.assertIn("project_summary", payload)
        self.assertIn("relevant_files", payload)
        self.assertEqual(state["context_metrics"]["last_step_id"], 2)

    def test_builder_context_trims_low_priority_files_to_fit_token_budget(self):
        (self.root / "src" / "models.py").write_text(
            ("class Contract:\n    value = 'stable_model_contract'\n" * 180),
            encoding="utf-8",
        )
        state = self.base_state(context_limits={
            "max_context_tokens": 1800, "max_context_chars": 48000,
            "max_file_chars": 12000, "max_total_file_chars": 24000,
            "max_history_events": 8, "max_summary_chars": 6000,
            "max_inventory_files": 250,
        })
        step = state["steps"][1]
        step["context_files"] = ["src/models.py"]
        payload = json.loads(build_step_context(state, step, self.root))
        self.assertLessEqual(
            state["context_metrics"]["estimated_context_tokens"], 1800
        )
        self.assertEqual(
            payload["existing_target_content"],
            (self.root / "src" / "service.py").read_text(encoding="utf-8"),
        )
        self.assertNotIn(
            "src/service.py", {item["path"] for item in payload["relevant_files"]}
        )

    def test_context_budget_rejects_too_small_limit(self):
        state = self.base_state(context_limits={
            "max_context_tokens": 10, "max_context_chars": 100,
            "max_file_chars": 20, "max_total_file_chars": 20,
            "max_history_events": 1, "max_summary_chars": 50,
            "max_inventory_files": 10,
        })
        with self.assertRaises(ValueError):
            build_step_context(state, state["steps"][1], self.root)

    def test_planner_context_uses_inventory_and_completed_commands(self):
        state = self.base_state(done_commands=["python -m unittest"])
        payload = json.loads(build_planner_context(state, self.root))
        self.assertIn("src/service.py", payload["repository_file_inventory"])
        self.assertEqual(payload["completed_commands"], ["python -m unittest"])
        self.assertTrue(any(
            item["path"] == "README.md" and "Existing public interfaces" in item["content"]
            for item in payload["project_overview_files"]
        ))

    def test_project_hidden_configuration_and_state_directories_are_indexed(self):
        hidden_workflow = self.root / ".github" / "workflows"
        hidden_workflow.mkdir(parents=True)
        (hidden_workflow / "deploy.yml").write_text("name: deploy\n", encoding="utf-8")
        project_state = self.root / "state"
        project_state.mkdir()
        (project_state / "store.py").write_text("class Store: pass\n", encoding="utf-8")
        inventory = set(repository_inventory(self.root))
        self.assertIn(".github/workflows/deploy.yml", inventory)
        self.assertIn("state/store.py", inventory)

    def test_path_traversal_and_protected_paths_are_not_selected(self):
        state = self.base_state()
        with self.assertRaises(ValueError):
            select_relevant_files(state, {"target_file": "../outside.py"}, self.root)
        state["steps"][1]["context_files"] = [".env"]
        paths = {
            item["path"] for item in
            select_relevant_files(state, state["steps"][1], self.root)
        }
        self.assertNotIn(".env", paths)


    def test_summary_and_metrics_survive_partitioned_cross_run_reload(self):
        state = self.base_state()
        build_step_context(state, state["steps"][1], self.root)
        save_partitioned_state(state, self.root)

        restored = load_current_state(self.root)

        self.assertEqual(restored["context_summary"], state["context_summary"])
        self.assertEqual(restored["context_metrics"], state["context_metrics"])
        self.assertEqual(restored["context_limits"], state["context_limits"])
        restored["steps"][1]["done"] = True
        next_context = json.loads(
            build_step_context(restored, restored["steps"][1], self.root)
        )
        self.assertIn("Build service", next_context["project_summary"])
        self.assertEqual(restored["context_metrics"]["last_step_id"], 2)

    def test_existing_target_content_is_explicitly_supplied_to_builder(self):
        state = self.base_state()
        payload = json.loads(build_step_context(state, state["steps"][1], self.root))
        self.assertEqual(
            payload["existing_target_content"],
            (self.root / "src" / "service.py").read_text(encoding="utf-8"),
        )

    def test_symlinked_parent_cannot_read_outside_repository(self):
        outside = Path(self.temp.name).parent / (self.root.name + "-outside")
        outside.mkdir(exist_ok=True)
        secret = outside / "secret.py"
        secret.write_text("SECRET = 'outside'\n", encoding="utf-8")
        try:
            (self.root / "linked").symlink_to(outside, target_is_directory=True)
            state = self.base_state()
            state["steps"][1]["context_files"] = ["linked/secret.py"]
            files = select_relevant_files(state, state["steps"][1], self.root)
            self.assertNotIn("linked/secret.py", {item["path"] for item in files})
        finally:
            secret.unlink(missing_ok=True)
            outside.rmdir()

    def test_file_content_and_inventory_limits_are_enforced(self):
        state = self.base_state(context_limits={
            "max_context_tokens": 12000, "max_context_chars": 48000,
            "max_file_chars": 40, "max_total_file_chars": 60,
            "max_history_events": 2, "max_summary_chars": 300,
            "max_inventory_files": 3,
        })
        files = select_relevant_files(state, state["steps"][1], self.root)
        self.assertLessEqual(sum(len(item["content"]) for item in files), 60)
        self.assertTrue(all(len(item["content"]) <= 40 for item in files))

if __name__ == "__main__":
    unittest.main()

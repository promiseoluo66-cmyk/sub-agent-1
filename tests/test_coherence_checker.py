import json
import tempfile
import unittest
from pathlib import Path

from coherence_checker import check_coherence


class CoherenceCheckerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def write(self, path, content):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    def state(self, steps):
        return {"task_id": "coherence-test", "steps": steps}

    def test_valid_python_local_import_passes(self):
        self.write("src/models.py", "class User:\n    pass\n")
        self.write("src/service.py", "from src.models import User\n\ndef run():\n    return User()\n")
        report = check_coherence(self.state([
            {"id": 1, "target_file": "src/models.py", "done": True},
            {"id": 2, "target_file": "src/service.py", "done": True, "depends_on": [1]},
        ]), self.root)
        self.assertTrue(report["passed"], report)
        self.assertEqual(report["summary"]["files_checked"], 2)

    def test_missing_python_module_and_symbol_are_errors(self):
        self.write("src/service.py", "from src.missing import MissingThing\n")
        report = check_coherence(self.state([
            {"id": 1, "target_file": "src/service.py", "done": True},
        ]), self.root)
        codes = {item["code"] for item in report["findings"]}
        self.assertIn("BROKEN_PYTHON_IMPORT", codes)

    def test_missing_python_imported_symbol_is_detected(self):
        self.write("src/models.py", "class User:\n    pass\n")
        self.write("src/service.py", "from src.models import MissingThing\n")
        report = check_coherence(self.state([
            {"id": 1, "target_file": "src/models.py", "done": True},
            {"id": 2, "target_file": "src/service.py", "done": True},
        ]), self.root)
        self.assertIn("MISSING_IMPORTED_SYMBOL", {x["code"] for x in report["findings"]})

    def test_javascript_named_import_must_be_exported(self):
        self.write("web/models.js", "export const User = {};\\n")
        self.write("web/app.js", "import { Missing } from './models.js';\\n")
        report = check_coherence(self.state([
            {"id": 1, "target_file": "web/models.js", "done": True},
            {"id": 2, "target_file": "web/app.js", "done": True},
        ]), self.root)
        self.assertIn("MISSING_EXPORTED_SYMBOL", {x["code"] for x in report["findings"]})

    def test_dependency_cycle_is_reported(self):
        self.write("src/a.py", "VALUE = 1\\n")
        self.write("src/b.py", "VALUE = 2\\n")
        report = check_coherence(self.state([
            {"id": 1, "target_file": "src/a.py", "done": True, "depends_on": [2]},
            {"id": 2, "target_file": "src/b.py", "done": True, "depends_on": [1]},
        ]), self.root)
        self.assertIn("CYCLIC_DEPENDENCY", {x["code"] for x in report["findings"]})

    def test_javascript_relative_import_must_resolve(self):
        self.write("web/app.js", "import { run } from './missing.js';\nrun();\n")
        report = check_coherence(self.state([
            {"id": 1, "target_file": "web/app.js", "done": True},
        ]), self.root)
        self.assertIn("BROKEN_JAVASCRIPT_IMPORT", {x["code"] for x in report["findings"]})

    def test_schema_file_reference_and_json_pointer_are_checked(self):
        self.write("schemas/base.json", json.dumps({"definitions": {"User": {"type": "object"}}}))
        self.write("schemas/entry.json", json.dumps({"$ref": "./base.json#/definitions/Missing"}))
        report = check_coherence(self.state([
            {"id": 1, "target_file": "schemas/base.json", "done": True},
            {"id": 2, "target_file": "schemas/entry.json", "done": True},
        ]), self.root)
        self.assertIn("BROKEN_SCHEMA_REFERENCE", {x["code"] for x in report["findings"]})

    def test_valid_relative_schema_reference_with_dot_slash_passes(self):
        self.write("schemas/base.json", json.dumps({"definitions": {"User": {"type": "object"}}}))
        self.write("schemas/entry.json", json.dumps({"$ref": "./base.json#/definitions/User"}))
        report = check_coherence(self.state([
            {"id": 1, "target_file": "schemas/base.json", "done": True},
            {"id": 2, "target_file": "schemas/entry.json", "done": True},
        ]), self.root)
        self.assertTrue(report["passed"], report)

    def test_invalid_json_and_incomplete_markers_are_reported(self):
        self.write("src/config.json", "{invalid")
        self.write("src/app.py", "# TODO: finish this\nraise NotImplementedError()\n")
        report = check_coherence(self.state([
            {"id": 1, "target_file": "src/config.json", "done": True},
            {"id": 2, "target_file": "src/app.py", "done": True},
        ]), self.root)
        codes = {item["code"] for item in report["findings"]}
        self.assertIn("INVALID_JSON", codes)
        self.assertIn("UNRESOLVED_MARKER", codes)
        self.assertIn("NOT_IMPLEMENTED", codes)

    def test_package_keyword_todo_is_not_an_unresolved_marker(self):
        self.write("pyproject.toml", '[project]\\nname = "taskforge"\\nkeywords = ["todo", "tasks"]\\n')
        report = check_coherence(self.state([
            {"id": 1, "target_file": "pyproject.toml", "done": True},
        ]), self.root)
        self.assertTrue(report["passed"], report)
        self.assertNotIn("UNRESOLVED_MARKER", {x["code"] for x in report["findings"]})

    def test_lowercase_marker_in_comment_is_detected(self):
        self.write("src/app.py", "# todo: finish implementation\\n")
        report = check_coherence(self.state([
            {"id": 1, "target_file": "src/app.py", "done": True},
        ]), self.root)
        self.assertIn("UNRESOLVED_MARKER", {x["code"] for x in report["findings"]})

    def test_missing_target_and_dependency_are_reported(self):
        report = check_coherence(self.state([
            {"id": 1, "target_file": "src/missing.py", "done": True},
            {"id": 2, "target_file": "src/app.py", "done": True, "depends_on": [99]},
        ]), self.root)
        codes = {item["code"] for item in report["findings"]}
        self.assertIn("MISSING_GENERATED_FILE", codes)
        self.assertIn("MISSING_DEPENDENCY", codes)

    def test_dependency_not_completed_blocks_coherence(self):
        self.write("src/a.py", "VALUE = 1\n")
        self.write("src/b.py", "VALUE = 2\n")
        report = check_coherence(self.state([
            {"id": 1, "target_file": "src/a.py", "done": False},
            {"id": 2, "target_file": "src/b.py", "done": True, "depends_on": [1]},
        ]), self.root)
        self.assertIn("INCOMPLETE_DEPENDENCY", {x["code"] for x in report["findings"]})

    def test_unsafe_target_path_is_rejected(self):
        report = check_coherence(self.state([
            {"id": 1, "target_file": "../outside.py", "done": True},
        ]), self.root)
        self.assertIn("UNSAFE_TARGET_PATH", {x["code"] for x in report["findings"]})

    def test_report_shape_is_stable_and_structured(self):
        self.write("src/ok.py", "VALUE = 1\n")
        report = check_coherence(self.state([
            {"id": 1, "target_file": "src/ok.py", "done": True},
        ]), self.root)
        self.assertEqual(report["schema_version"], 1)
        self.assertEqual(set(report), {"schema_version", "passed", "summary", "findings"})
        self.assertEqual(report["summary"]["errors"], 0)
        self.assertEqual(report["findings"], [])


if __name__ == "__main__":
    unittest.main()

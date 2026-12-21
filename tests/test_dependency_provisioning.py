import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import dependency_provisioning as deps


class DependencyProvisioningTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        shutil.rmtree(deps._venv_path(self.root), ignore_errors=True)
        self.temp.cleanup()

    def test_declared_pyproject_test_extra_is_installed_before_verification(self):
        (self.root / "pyproject.toml").write_text(
            '[build-system]\nrequires = ["setuptools"]\nbuild-backend = "setuptools.build_meta"\n'
            '[project]\nname = "sample"\nversion = "0.1.0"\n'
            '[project.optional-dependencies]\ntest = ["pytest"]\n',
            encoding="utf-8",
        )
        with patch.object(deps, "_run") as run:
            report = deps.provision_declared(self.root)
        self.assertEqual(report["status"], "installed")
        command = run.call_args.args[0]
        self.assertIn("-e", command)
        self.assertIn(".[test]", command)
        self.assertTrue(Path(report["python"]).is_file())
        self.assertTrue(Path(report["python_bin"]).is_dir())

    def test_allowlisted_missing_import_is_pinned_and_auto_installed(self):
        with patch.object(deps, "_run") as run:
            record = deps.install_allowlisted("python", "requests", self.root)
        self.assertEqual(record["package"], "requests==2.32.3")
        self.assertFalse(record["declared_by_builder"])
        self.assertEqual(run.call_count, 1)
        self.assertIn("requests==2.32.3", run.call_args.args[0])

    def test_unknown_package_is_never_installed(self):
        output = "ModuleNotFoundError: No module named 'evil_package_xyz'"
        classified = deps.classify_missing_dependency(output, self.root)
        self.assertEqual(classified, {
            "language": "python", "name": "evil_package_xyz", "allowlisted": False
        })
        with patch.object(deps, "_run") as run:
            with self.assertRaisesRegex(deps.DependencyProvisionError,
                                        "undeclared_dependency: evil_package_xyz"):
                deps.install_allowlisted("python", "evil_package_xyz", self.root)
        run.assert_not_called()

    def test_unknown_dependency_feedback_requires_builder_manifest_correction(self):
        feedback = deps.builder_dependency_feedback("python", "evil_package_xyz")
        self.assertIn("NOT installed", feedback)
        self.assertIn("pyproject.toml or requirements.txt", feedback)
        self.assertIn("remove or replace", feedback)

    def test_install_and_verification_environments_exclude_ci_credentials(self):
        previous = {key: os.environ.get(key) for key in ("GH_PAT", "LLM_API_KEY")}
        os.environ["GH_PAT"] = "must-not-leak"
        os.environ["LLM_API_KEY"] = "must-not-leak"
        try:
            env = deps.verification_environment(self.root)
            self.assertNotIn("GH_PAT", env)
            self.assertNotIn("LLM_API_KEY", env)
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

    def test_worker_invokes_builder_correction_and_reverification(self):
        source = Path("worker_loop.py").read_text(encoding="utf-8")
        self.assertIn("classify_missing_dependency(output, root)", source)
        self.assertIn("builder_dependency_feedback(language, name)", source)
        self.assertIn("builder(state, step, root=root)", source)
        self.assertIn('rc, output = run_cmd(step["verify"], cwd=root, env=env)', source)


if __name__ == "__main__":
    unittest.main()

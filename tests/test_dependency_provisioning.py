import json
import os
import shutil
import subprocess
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
        (self.root / "src").mkdir()
        (self.root / "pyproject.toml").write_text(
            '[build-system]\nrequires = ["setuptools"]\nbuild-backend = "setuptools.build_meta"\n'
            '[project]\nname = "sample"\nversion = "0.1.0"\n'
            '[project.optional-dependencies]\ntest = ["pytest"]\n',
            encoding="utf-8",
        )
        def fake_install(argv, root, timeout=600):
            site = subprocess.check_output(
                [argv[0], "-c", "import site; print(site.getsitepackages()[0])"],
                text=True,
            ).strip()
            package = Path(site) / "pytest"
            package.mkdir(exist_ok=True)
            (package / "__init__.py").write_text("__version__ = 'test-stub'\n", encoding="utf-8")

        with patch.object(deps, "_run", side_effect=fake_install) as run:
            report = deps.provision_declared(self.root)
        self.assertEqual(report["status"], "installed")
        command = run.call_args.args[0]
        self.assertIn("pytest", command)
        self.assertNotIn("-e", command)
        self.assertNotIn(".", command[command.index("install") + 1:])
        self.assertFalse((self.root / "src" / "sample.egg-info").exists())
        self.assertTrue(Path(report["python"]).is_file())
        env = deps.verification_environment(self.root)
        self.assertIn(str(self.root / "src"), env["PYTHONPATH"])
        self.assertTrue(Path(report["python_bin"]).is_dir())
        verification = subprocess.run(
            [report["python"], "-c", "import pytest; print('pytest-ready')"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(verification.returncode, 0, verification.stderr)
        self.assertIn("pytest-ready", verification.stdout)

    def test_allowlisted_missing_import_is_pinned_and_auto_installed(self):
        def fake_install(argv, root, timeout=300):
            site = subprocess.check_output(
                [argv[0], "-c", "import site; print(site.getsitepackages()[0])"],
                text=True,
            ).strip()
            package = Path(site) / "requests"
            package.mkdir(exist_ok=True)
            (package / "__init__.py").write_text("__version__ = 'test-stub'\n", encoding="utf-8")

        with patch.object(deps, "_run", side_effect=fake_install) as run:
            record = deps.install_allowlisted("python", "requests", self.root)
        self.assertEqual(record["package"], "requests==2.32.3")
        self.assertFalse(record["declared_by_builder"])
        self.assertEqual(run.call_count, 1)
        self.assertIn("requests==2.32.3", run.call_args.args[0])
        verification = subprocess.run(
            [str(deps._venv_path(self.root) / "bin" / "python"),
             "-c", "import requests; print('requests-ready')"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(verification.returncode, 0, verification.stderr)
        self.assertIn("requests-ready", verification.stdout)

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

    def test_builder_is_retried_then_dependencies_are_reprovisioned_and_verified(self):
        events = []
        state = {"fixed": False}

        def builder(feedback):
            events.append("builder")
            self.assertIn("evil_package_xyz", feedback)
            self.assertIn("NOT installed", feedback)
            state["fixed"] = True

        def provision():
            events.append("provision")

        def verify():
            events.append("verify")
            return (0, "passed") if state["fixed"] else (1, "missing")

        result = deps.retry_with_builder_correction(
            "python", "evil_package_xyz", builder, provision, verify
        )
        self.assertEqual(result, (0, "passed"))
        self.assertEqual(events, ["builder", "provision", "verify"])

    def test_worker_invokes_builder_correction_and_reverification(self):
        source = Path("worker_loop.py").read_text(encoding="utf-8")
        self.assertIn("classify_missing_dependency(output, root)", source)
        self.assertIn("retry_with_builder_correction(", source)
        self.assertIn("builder(state, step, root=root)", source)
        self.assertIn('rc, output = run_cmd(step["verify"], cwd=root, env=env)', source)


if __name__ == "__main__":
    unittest.main()

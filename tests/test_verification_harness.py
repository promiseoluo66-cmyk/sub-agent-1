import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

from verification_harness import run_verification, VerificationError


class VerificationHarnessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / ".agent").mkdir()

    def tearDown(self):
        self.temp.cleanup()

    def write_manifest(self, value):
        path = self.root / ".agent" / "verification.json"
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def test_runs_command_and_checks_json_output(self):
        (self.root / "result.json").write_text('{"ok": true}', encoding="utf-8")
        self.write_manifest({
            "schema_version": 1,
            "checks": [{
                "name": "assert result",
                "argv": [sys.executable, "-c", "print('acceptance-ok')"],
                "stdout_contains": ["acceptance-ok"],
                "json_assertions": [{"path": "result.json", "key": ["ok"], "equals": True}]
            }]
        })
        report = run_verification(self.root)
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["results"][0]["status"], "passed")

    def test_accepts_taskforge_legacy_command_field(self):
        # TaskForge's generated .agent/verification.json currently emits
        # "command", while the harness historically required "argv".
        self.write_manifest({
            "schema_version": 1,
            "checks": [{
                "name": "legacy TaskForge command",
                "command": [sys.executable, "-c", "print('legacy-command-ok')"],
                "stdout_contains": ["legacy-command-ok"]
            }]
        })
        report = run_verification(self.root)
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["results"][0]["status"], "passed")

    def test_accepts_900_second_timeout(self):
        self.write_manifest({"schema_version": 1, "checks": [{
            "argv": [sys.executable, "-c", "print('within-timeout-cap')"],
            "timeout_seconds": 900
        }]})
        report = run_verification(self.root)
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["results"][0]["status"], "passed")

    def test_rejects_timeout_outside_1_to_900_seconds(self):
        for timeout in (0, 901, True):
            with self.subTest(timeout=timeout):
                self.write_manifest({"schema_version": 1, "checks": [{
                    "argv": [sys.executable, "-c", "print('must-not-run')"],
                    "timeout_seconds": timeout
                }]})
                report = run_verification(self.root)
                self.assertEqual(report["status"], "failed")
                self.assertEqual(report["results"][0]["name"], "harness")
                self.assertIn(
                    "check_1.timeout_seconds must be between 1 and 900",
                    report["results"][0]["failures"][0]
                )

    def test_rejects_parent_traversal_and_credentials(self):
        self.write_manifest({"schema_version": 1, "checks": [{
            "argv": [sys.executable, "-c", "print(1)"], "cwd": "../"
        }]})
        self.assertEqual(run_verification(self.root)["status"], "failed")
        self.write_manifest({"schema_version": 1, "checks": [{
            "argv": [sys.executable, "-c", "print(1)"], "env": {"GH_PAT": "secret"}
        }]})
        self.assertEqual(run_verification(self.root)["status"], "failed")

    def test_timeout_is_reported(self):
        self.write_manifest({"schema_version": 1, "checks": [{
            "argv": [sys.executable, "-c", "import time; time.sleep(2)"],
            "timeout_seconds": 1
        }]})
        self.assertEqual(run_verification(self.root)["status"], "failed")

    def test_overall_deadline_defers_remaining_checks(self):
        self.write_manifest({"schema_version": 1, "checks": [{
            "argv": [sys.executable, "-c", "print('should-not-run')"],
            "timeout_seconds": 10
        }]})
        report = run_verification(self.root, deadline=__import__("time").monotonic() - 1)
        self.assertEqual(report["status"], "deferred")
        self.assertEqual(report["results"][0]["status"], "deferred")

    def test_missing_manifest_is_skipped(self):
        self.assertEqual(run_verification(self.root)["status"], "skipped")

    def test_service_is_terminated_after_checks(self):
        ready = self.root / "ready.flag"
        script = (
            "import pathlib,time; pathlib.Path(" + repr(str(ready)) +
            ").write_text('ready'); time.sleep(30)"
        )
        self.write_manifest({
            "schema_version": 1,
            "services": [{
                "name": "test service", "argv": [sys.executable, "-c", script],
                "ready_file": "ready.flag", "startup_timeout_seconds": 5
            }],
            "checks": [{"argv": [sys.executable, "-c", "print('ok')"], "stdout_contains": ["ok"]}]
        })
        report = run_verification(self.root)
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["results"][0]["status"], "ready")
        self.assertEqual(report["results"][-1]["status"], "passed")


if __name__ == "__main__":
    unittest.main()

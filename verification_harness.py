"""Deterministic, bounded end-to-end verification recipes.

Recipes are JSON data, not shell scripts. Commands are executed with shell=False,
a minimal environment, repository-confined working directories, and timeouts.
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
from pathlib import Path


DEFAULT_MANIFEST = ".agent/verification.json"
MAX_COMMANDS = 20
# A single verification command may need up to 15 minutes (TaskForge's
# generated full-suite check uses 900 seconds). The worker's monotonic
# deadline still caps the effective runtime when less time remains.
MAX_TIMEOUT_SECONDS = 900


class VerificationError(ValueError):
    pass


def _relative_path(value, root, label):
    if not isinstance(value, str) or not value.strip():
        raise VerificationError(f"{label} must be a non-empty relative path")
    path = Path(value)
    if path.is_absolute() or ".." in path.parts:
        raise VerificationError(f"{label} must stay inside the repository")
    resolved = (root / path).resolve()
    try:
        resolved.relative_to(root.resolve())
    except ValueError as exc:
        raise VerificationError(f"{label} escapes the repository") from exc
    return resolved


def _argv(value, label):
    if not isinstance(value, list) or not value or len(value) > 40:
        raise VerificationError(f"{label}.argv must be a non-empty array (max 40 items)")
    if any(not isinstance(part, str) or not part or "\x00" in part for part in value):
        raise VerificationError(f"{label}.argv entries must be non-empty strings")
    return value


def _timeout(value, label):
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= MAX_TIMEOUT_SECONDS:
        raise VerificationError(f"{label}.timeout_seconds must be between 1 and {MAX_TIMEOUT_SECONDS}")
    return value


def _environment(extra, base=None):
    source = base if isinstance(base, dict) else os.environ
    allowed = {key: source[key] for key in ("PATH", "HOME", "SYSTEMROOT", "WINDIR", "TMP", "TEMP", "PYTHONNOUSERSITE") if key in source}
    if extra is None:
        return allowed
    if not isinstance(extra, dict) or len(extra) > 30:
        raise VerificationError("env must be an object with at most 30 entries")
    for key, value in extra.items():
        if not isinstance(key, str) or not key.replace("_", "").isalnum() or not isinstance(value, str):
            raise VerificationError("environment keys and values must be strings")
        if key.upper() in {"GH_PAT", "LLM_API_KEY", "GITHUB_TOKEN", "ACTIONS_RUNTIME_TOKEN"}:
            raise VerificationError("verification recipes cannot inject credentials")
        allowed[key] = value
    return allowed


def _command(spec, root, label, base_env=None):
    if not isinstance(spec, dict):
        raise VerificationError(f"{label} must be an object")
    cwd = _relative_path(spec.get("cwd", "."), root, f"{label}.cwd")
    if not cwd.is_dir():
        raise VerificationError(f"{label}.cwd does not exist")
    return {
        "name": str(spec.get("name") or label)[:120],
        # TaskForge's generated manifest currently uses the legacy "command"
        # key; accept it as an alias while keeping "argv" canonical.
        "argv": _argv(spec["argv"] if "argv" in spec else spec.get("command"), label),
        "cwd": cwd,
        "timeout": _timeout(spec.get("timeout_seconds", 60), label),
        "env": _environment(spec.get("env"), base_env),
        "expected_exit_code": spec.get("expected_exit_code", 0),
        "stdout_contains": spec.get("stdout_contains", []),
        "stderr_contains": spec.get("stderr_contains", []),
        "files_exist": spec.get("files_exist", []),
        "json_assertions": spec.get("json_assertions", []),
    }


def _assertions(command, result, root):
    failures = []
    expected = command["expected_exit_code"]
    if not isinstance(expected, int) or isinstance(expected, bool):
        raise VerificationError(f"{command['name']}.expected_exit_code must be an integer")
    if result.returncode != expected:
        failures.append(f"exit code {result.returncode}, expected {expected}")
    for field, output in (("stdout_contains", result.stdout), ("stderr_contains", result.stderr)):
        values = command[field]
        if not isinstance(values, list) or any(not isinstance(x, str) for x in values):
            raise VerificationError(f"{command['name']}.{field} must be an array of strings")
        for value in values:
            if value not in output:
                failures.append(f"{field} missing {value!r}")
    files = command["files_exist"]
    if not isinstance(files, list):
        raise VerificationError(f"{command['name']}.files_exist must be an array")
    for value in files:
        if not _relative_path(value, root, f"{command['name']}.files_exist").is_file():
            failures.append(f"required file missing: {value}")
    assertions = command["json_assertions"]
    if not isinstance(assertions, list):
        raise VerificationError(f"{command['name']}.json_assertions must be an array")
    for assertion in assertions:
        if not isinstance(assertion, dict) or "path" not in assertion or "equals" not in assertion:
            raise VerificationError(f"{command['name']} has an invalid JSON assertion")
        file_path = _relative_path(assertion["path"], root, "json_assertions.path")
        try:
            data = json.loads(file_path.read_text(encoding="utf-8"))
            actual = data
            for key in assertion.get("key", []):
                actual = actual[key]
            if actual != assertion["equals"]:
                failures.append(f"JSON assertion failed for {assertion['path']}")
        except (OSError, ValueError, KeyError, TypeError, IndexError):
            failures.append(f"JSON assertion could not be evaluated for {assertion['path']}")
    return failures


def run_verification(root=".", manifest=DEFAULT_MANIFEST, deadline=None, base_env=None):
    """Run a recipe manifest and return a serializable audit report."""
    root = Path(root).resolve()
    manifest_path = _relative_path(manifest, root, "manifest")
    if not manifest_path.is_file():
        return {"schema_version": 1, "status": "skipped", "reason": "manifest_not_found", "results": []}
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise VerificationError(f"unable to read verification manifest: {exc}") from exc
    if not isinstance(data, dict) or data.get("schema_version") != 1:
        raise VerificationError("verification manifest schema_version must be 1")
    checks = data.get("checks", [])
    services = data.get("services", [])
    teardown = data.get("teardown", [])
    if not isinstance(checks, list) or not isinstance(services, list) or not isinstance(teardown, list):
        raise VerificationError("checks, services, and teardown must be arrays")
    if len(checks) + len(services) + len(teardown) > MAX_COMMANDS:
        raise VerificationError(f"verification recipe exceeds {MAX_COMMANDS} total commands")

    report = {"schema_version": 1, "status": "passed", "results": [], "started_at": time.time()}
    def bounded_timeout(requested):
        if deadline is None:
            return requested
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("worker runtime deadline reached during E2E verification")
        return max(1, min(requested, int(remaining)))
    processes = []
    service_logs = []
    try:
        for index, service_spec in enumerate(services):
            service = _command(service_spec, root, f"service_{index + 1}", base_env)
            ready_file = _relative_path(service_spec.get("ready_file"), root, f"{service['name']}.ready_file")
            log = tempfile.TemporaryFile(mode="w+t", encoding="utf-8")
            process = subprocess.Popen(service["argv"], cwd=service["cwd"], env=service["env"],
                                       stdout=log, stderr=subprocess.STDOUT, text=True)
            processes.append((service, process, ready_file))
            service_logs.append(log)
            startup_deadline = time.monotonic() + bounded_timeout(_timeout(service_spec.get("startup_timeout_seconds", 30), service["name"]))
            while time.monotonic() < startup_deadline and process.poll() is None and not ready_file.exists():
                time.sleep(0.1)
            if process.poll() is not None or not ready_file.exists():
                raise VerificationError(f"service {service['name']} failed to become ready")
            report["results"].append({"name": service["name"], "status": "ready"})

        for index, check_spec in enumerate(checks):
            command = _command(check_spec, root, f"check_{index + 1}", base_env)
            result = subprocess.run(command["argv"], cwd=command["cwd"], env=command["env"],
                                    capture_output=True, text=True, timeout=bounded_timeout(command["timeout"]), shell=False)
            failures = _assertions(command, result, root)
            report["results"].append({
                "name": command["name"], "status": "failed" if failures else "passed",
                "return_code": result.returncode, "failures": failures,
                "stdout_excerpt": result.stdout[-2000:], "stderr_excerpt": result.stderr[-2000:],
            })
            if failures:
                report["status"] = "failed"
                break
    except TimeoutError as exc:
        report["status"] = "deferred"
        report["reason"] = str(exc)
        report["results"].append({"name": "runtime_deadline", "status": "deferred", "failures": [str(exc)]})
    except subprocess.TimeoutExpired as exc:
        report["status"] = "failed"
        report["results"].append({"name": "timeout", "status": "failed", "failures": [str(exc)]})
    except Exception as exc:
        report["status"] = "failed"
        report["results"].append({"name": "harness", "status": "failed", "failures": [str(exc)[:1000]]})
    finally:
        for service, process, _ in reversed(processes):
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
            report["results"].append({"name": service["name"] + ":teardown",
                                      "status": "passed" if process.poll() is not None else "failed"})
        for log in service_logs:
            log.close()
        for index, teardown_spec in enumerate(teardown):
            try:
                command = _command(teardown_spec, root, f"teardown_{index + 1}", base_env)
                result = subprocess.run(command["argv"], cwd=command["cwd"], env=command["env"],
                                        capture_output=True, text=True, timeout=min(command["timeout"], 5), shell=False)
                failures = _assertions(command, result, root)
                report["results"].append({"name": command["name"] + ":teardown",
                                          "status": "failed" if failures else "passed", "failures": failures})
                if failures:
                    report["status"] = "failed"
            except Exception as exc:
                report["status"] = "failed"
                report["results"].append({"name": f"teardown_{index + 1}", "status": "failed",
                                          "failures": [str(exc)[:1000]]})
    report["finished_at"] = time.time()
    return report

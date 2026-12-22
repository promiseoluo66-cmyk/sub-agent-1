"""Secure manifest-first provisioning with credential-free installers and pinned adaptive recovery."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
import venv
from pathlib import Path

ALLOWLIST_PATH = Path(__file__).with_name("dependency_allowlist.json")


def _venv_path(root: Path) -> Path:
    identity = hashlib.sha256(str(root.resolve()).encode("utf-8")).hexdigest()[:20]
    return Path(tempfile.gettempdir()) / "taskforge-dependency-envs" / identity
MISSING_PATTERNS = (
    re.compile(r"No module named ['\"]([A-Za-z_][A-Za-z0-9_]*)['\"]"),
    re.compile(r"ModuleNotFoundError:\s*([A-Za-z_][A-Za-z0-9_]*)"),
    re.compile(r"Cannot find module ['\"]([^'\"]+)['\"]"),
    re.compile(r"Cannot find package ['\"]([^'\"]+)['\"]"),
)


class DependencyProvisionError(RuntimeError):
    pass


def _safe_env(root: Path, bin_dir: Path | None = None) -> dict[str, str]:
    """Never pass CI, provider, cloud, or repository credentials to package tools."""
    keep = {"PATH", "HOME", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR",
            "LANG", "LC_ALL", "APPDATA", "LOCALAPPDATA", "USERPROFILE"}
    env = {k: v for k, v in os.environ.items() if k.upper() in keep}
    paths = []
    if bin_dir:
        paths.append(str(bin_dir))
    paths.append(env.get("PATH", ""))
    env["PATH"] = os.pathsep.join(p for p in paths if p)
    env["HOME"] = env.get("HOME", str(root))
    env["PYTHONNOUSERSITE"] = "1"
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    env["PIP_NO_INPUT"] = "1"
    return env


def _run(argv: list[str], root: Path, timeout: int = 600, bin_dir: Path | None = None):
    result = subprocess.run(argv, cwd=root, env=_safe_env(root, bin_dir),
                            capture_output=True, text=True, timeout=timeout, shell=False)
    output = (result.stdout or "") + (result.stderr or "")
    if result.returncode:
        raise DependencyProvisionError(
            f"dependency provisioning command failed ({result.returncode}): {output[-2000:]}"
        )
    return output[-2000:]


def _load_allowlist(path: Path = ALLOWLIST_PATH):
    data = json.loads(path.read_text(encoding="utf-8"))
    if set(data) != {"python", "node"}:
        raise DependencyProvisionError("dependency allowlist has an invalid schema")
    return data


def detect_manifests(root: str | Path) -> dict[str, bool]:
    root = Path(root).resolve()
    return {
        "pyproject": (root / "pyproject.toml").is_file(),
        "requirements": (root / "requirements.txt").is_file(),
        "package": (root / "package.json").is_file(),
        "package_lock": (root / "package-lock.json").is_file(),
    }


def _python_project_dependencies(root: Path) -> list[str]:
    """Return declared runtime and test dependencies without installing the project.

    Installing a local project invokes the build backend in the project tree and
    can create egg-info/build files there. The worker provisions dependencies
    only; source imports are supplied through PYTHONPATH.
    """
    path = root / "pyproject.toml"
    if not path.is_file():
        return []
    try:
        import tomllib
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    project = data.get("project", {})
    if not isinstance(project, dict):
        return []
    dependencies = project.get("dependencies", [])
    if not isinstance(dependencies, list):
        dependencies = []
    optional = project.get("optional-dependencies", {})
    test_dependencies = optional.get("test", []) if isinstance(optional, dict) else []
    if not isinstance(test_dependencies, list):
        test_dependencies = []
    return [item for item in (*dependencies, *test_dependencies)
            if isinstance(item, str) and item.strip()]

def provision_declared(root: str | Path, timeout: int = 600) -> dict:
    """Install only dependencies declared by project manifests, before verification."""
    root = Path(root).resolve()
    found = detect_manifests(root)
    report = {"manifests": found, "installed": [], "status": "unchanged"}
    if found["pyproject"] or found["requirements"]:
        venv_dir = _venv_path(root)
        if not venv_dir.exists():
            venv.EnvBuilder(with_pip=True, clear=False).create(venv_dir)
        python = venv_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        if found["pyproject"]:
            declared = _python_project_dependencies(root)
            if declared:
                _run([str(python), "-m", "pip", "install", "--disable-pip-version-check",
                      "--no-input", "--only-binary=:all:", *declared], root, timeout)
            report["installed"].append("pyproject dependencies")
        if found["requirements"]:
            _run([str(python), "-m", "pip", "install", "--disable-pip-version-check",
                  "--no-input", "--only-binary=:all:", "-r", "requirements.txt"], root, timeout)
            report["installed"].append("requirements.txt")
        report["python"] = str(python)
        report["python_bin"] = str(python.parent)
    if found["package"]:
        if found["package_lock"]:
            _run(["npm", "ci", "--ignore-scripts", "--no-audit", "--no-fund"], root, timeout)
        else:
            _run(["npm", "install", "--ignore-scripts", "--no-audit", "--no-fund"], root, timeout)
        report["installed"].append("package.json")
    report["status"] = "installed" if report["installed"] else "no_manifest"
    return report


def verification_environment(root: str | Path) -> dict[str, str]:
    root = Path(root).resolve()
    python = _venv_path(root) / ("Scripts" if os.name == "nt" else "bin")
    node_bin = root / "node_modules" / ".bin"
    prepend = []
    if python.is_dir():
        prepend.append(str(python))
    if node_bin.is_dir():
        prepend.append(str(node_bin))
    env = _safe_env(root, Path(os.pathsep.join(prepend)) if prepend else None)
    # src-layout projects must be importable without installing the project itself.
    source_dir = root / "src"
    if source_dir.is_dir():
        existing = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = os.pathsep.join(
            item for item in (str(source_dir), existing) if item
        )
    return env


def missing_dependency(output: str) -> tuple[str, str] | None:
    for pattern in MISSING_PATTERNS:
        match = pattern.search(output or "")
        if match:
            raw = match.group(1)
            if pattern.pattern.startswith("Cannot find"):
                package = raw.split("/", 1)[0]
                if raw.startswith("@") and "/" in raw:
                    package = "/".join(raw.split("/")[:2])
                return "node", package
            return "python", raw.split(".", 1)[0]
    return None


def install_allowlisted(language: str, name: str, root: str | Path,
                        timeout: int = 300) -> dict:
    """Install one exact, pinned allowlisted dependency; unknown names fail closed."""
    root = Path(root).resolve()
    allowlist = _load_allowlist()
    entry = allowlist.get(language, {}).get(name)
    if not entry:
        raise DependencyProvisionError(f"undeclared_dependency: {name}")
    if language == "python":
        venv_dir = _venv_path(root)
        if not venv_dir.exists():
            venv.EnvBuilder(with_pip=True, clear=False).create(venv_dir)
        python = venv_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        package = f"{entry['distribution']}=={entry['version']}"
        _run([str(python), "-m", "pip", "install", "--disable-pip-version-check",
              "--no-input", "--only-binary=:all:", package], root, timeout)
    elif language == "node":
        package = f"{entry['package']}@{entry['version']}"
        _run(["npm", "install", "--ignore-scripts", "--no-save", "--no-audit",
              "--no-fund", package], root, timeout)
    else:
        raise DependencyProvisionError(f"unsupported dependency language: {language}")
    return {"language": language, "import": name, "package": package,
            "declared_by_builder": False, "event": "dependency_auto_installed"}


def classify_missing_dependency(output: str, root: str | Path,
                                allowlist_path: Path = ALLOWLIST_PATH):
    missing = missing_dependency(output)
    if not missing:
        return None
    language, name = missing
    data = _load_allowlist(allowlist_path)
    return {"language": language, "name": name,
            "allowlisted": name in data.get(language, {})}


def retry_with_builder_correction(language: str, name: str, builder_callback,
                                   provision_callback, verify_callback):
    """Ask Builder to fix an unknown dependency, reprovision, and verify again."""
    feedback = builder_dependency_feedback(language, name)
    builder_callback(feedback)
    provision_callback()
    return verify_callback()


def builder_dependency_feedback(language: str, name: str) -> str:
    manifest = "pyproject.toml or requirements.txt" if language == "python" else "package.json"
    return (
        f"undeclared_dependency: {name}. Verification reports that this dependency is missing, "
        f"and it is not in the version-controlled safe allowlist, so it was NOT installed. "
        f"Correct the deliverable: if {name} is a legitimate dependency, declare it in "
        f"{manifest}; otherwise remove or replace the undeclared usage. Return the complete "
        f"corrected file and ensure its verification passes."
    )

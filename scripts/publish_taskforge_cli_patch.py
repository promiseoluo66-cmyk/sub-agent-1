#!/usr/bin/env python3
"""Safely validate and optionally publish the reviewed TaskForge CLI patch to B2."""
from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROJECT_ID = "taskforge-25-step-acceptance-001"
PATCH = ROOT / "patches" / "taskforge-cli-import-fix.patch"
EXPECTED_CHANGED = {
    "src/taskforge/cli.py",
    "src/taskforge/storage.py",
    "tests/test_cli.py",
    "tests/test_storage.py",
}


def run(command: list[str], *, cwd: Path) -> None:
    print("+", " ".join(command), flush=True)
    subprocess.run(command, cwd=cwd, check=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("validate", "publish"), required=True)
    args = parser.parse_args()

    if not PATCH.is_file():
        raise RuntimeError("Reviewed PR #35 patch is missing")
    sys.path.insert(0, str(ROOT))
    from b2_workspace import B2Workspace

    with tempfile.TemporaryDirectory(prefix="taskforge-cli-publish-") as temp:
        base = Path(temp)
        source_root = base / "workspace"
        workspace = B2Workspace.from_env(PROJECT_ID, source_root)
        restored = workspace.restore()
        if restored <= 0:
            raise RuntimeError("Refusing to patch an empty B2 workspace")
        original_manifest = workspace.manifest
        before = workspace.local_snapshot()

        patch_file = base / "taskforge-cli-import-fix.patch"
        patch_file.write_bytes(PATCH.read_bytes())
        run(["patch", "--dry-run", "--batch", "--forward", "--no-backup-if-mismatch", "-p1", "-i", str(patch_file)], cwd=source_root)
        run(["patch", "--batch", "--forward", "--no-backup-if-mismatch", "-p1", "-i", str(patch_file)], cwd=source_root)

        after_patch = workspace.local_snapshot()
        changed = {
            path for path in set(before) | set(after_patch)
            if before.get(path) != after_patch.get(path)
        }
        if changed != EXPECTED_CHANGED:
            raise RuntimeError(
                "Patch changed an unexpected file set; expected "
                + ", ".join(sorted(EXPECTED_CHANGED))
                + "; observed "
                + ", ".join(sorted(changed))
            )

        run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
             "--no-input", "--timeout", "30", "--retries", "2", "-e", ".[dev]"], cwd=source_root)
        run([sys.executable, "-m", "compileall", "-q", "src", "tests"], cwd=source_root)
        run([sys.executable, "-m", "pytest", "-q"], cwd=source_root)
        # Editable installs may create local package metadata; never publish runner-generated files.
        for metadata_dir in source_root.glob("*.egg-info"):
            if metadata_dir.is_dir() and not metadata_dir.is_symlink():
                import shutil
                shutil.rmtree(metadata_dir)
        expected_snapshot = workspace.local_snapshot()

        if args.mode == "validate":
            print("PASS: exact B2 workspace restored; PR #35 patch scope, compile and full tests validated")
            return 0

        if workspace._get_manifest() != original_manifest:
            raise RuntimeError("B2 manifest changed during validation; refusing to publish")

        metrics = workspace.publish()
        print(
            f"Published {metrics['files']} files / {metrics['bytes']} bytes "
            f"(cleanup failures: {metrics['cleanup_failures']})"
        )

        verifier = B2Workspace.from_env(PROJECT_ID, base / "verified-workspace")
        verified_count = verifier.restore()
        if verified_count != len(expected_snapshot):
            raise RuntimeError("Post-publish file count differs from the tested workspace")
        if verifier.local_snapshot() != expected_snapshot:
            raise RuntimeError("Post-publish SHA-256 snapshot differs from the tested workspace")
        print("PASS: B2 publication independently restored and SHA-256 verified")
        print("PASS: only the four reviewed source/test paths changed; TaskForge state/checkpoints untouched")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

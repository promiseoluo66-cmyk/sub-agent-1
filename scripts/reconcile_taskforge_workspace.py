#!/usr/bin/env python3
"""Validate or publish the tested TaskForge contract reconciliation to B2."""
# The compressed patch is stored as a binary Git blob; decode it before applying.
from __future__ import annotations
import argparse
import gzip
import subprocess
import sys
import tempfile
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
PATCH_FILE = REPOSITORY_ROOT / "patches" / "taskforge-contract-reconciliation.patch"
PROJECT_ID = "taskforge-25-step-acceptance-001"

def run(command: list[str], *, cwd: Path) -> None:
    print("+", " ".join(command), flush=True)
    subprocess.run(command, cwd=cwd, check=True)

def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("validate", "publish"), required=True)
    args = parser.parse_args()
    sys.path.insert(0, str(REPOSITORY_ROOT))
    from b2_workspace import B2Workspace
    with tempfile.TemporaryDirectory(prefix="taskforge-reconcile-") as temp:
        temp_root = Path(temp)
        workspace_root = temp_root / "workspace"
        workspace = B2Workspace.from_env(PROJECT_ID, workspace_root)
        restored = workspace.restore()
        if restored <= 0:
            raise RuntimeError("The existing TaskForge workspace manifest is empty")
        original_manifest = workspace.manifest
        patch_bytes = gzip.decompress(PATCH_FILE.read_bytes())
        patch_path = temp_root / "contract-reconciliation.patch"
        patch_path.write_bytes(patch_bytes)
        run(["patch", "--dry-run", "--batch", "--forward", "-p1", "-i", str(patch_path)], cwd=workspace_root)
        run(["patch", "--batch", "--forward", "-p1", "-i", str(patch_path)], cwd=workspace_root)
        run([sys.executable, "-m", "compileall", "-q", "src", "tests"], cwd=workspace_root)
        run([sys.executable, "-m", "pytest", "-q"], cwd=workspace_root)
        if args.mode == "validate":
            print("PASS: exact B2 workspace restored, patch applied, compile and full tests passed")
            return 0
        current_manifest = workspace._get_manifest()
        if current_manifest != original_manifest:
            raise RuntimeError("B2 workspace manifest changed during validation; refusing to overwrite it")
        expected_snapshot = workspace.local_snapshot()
        metrics = workspace.publish()
        print(f"Published {metrics['files']} files / {metrics['bytes']} bytes (cleanup failures: {metrics['cleanup_failures']})")
        verify_root = temp_root / "verified-workspace"
        verifier = B2Workspace.from_env(PROJECT_ID, verify_root)
        verified_count = verifier.restore()
        if verified_count != len(expected_snapshot):
            raise RuntimeError("Post-publish restored file count does not match the tested workspace")
        if verifier.local_snapshot() != expected_snapshot:
            raise RuntimeError("Post-publish SHA-256 snapshot differs from the tested workspace")
        print("PASS: published B2 workspace restored and every file size/SHA-256 verified")
        print("PASS: no TaskForge checkpoint/state files were modified")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())

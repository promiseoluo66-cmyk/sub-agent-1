#!/usr/bin/env python3
"""Live B2Workspace integration test; does not import or run the LLM worker."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import sys
from pathlib import Path

# Running a script by path puts scripts/ (not the repository root) on sys.path.
# The workspace adapter lives at the repository root.
REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPOSITORY_ROOT))

from b2_workspace import B2Workspace


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def main() -> None:
    project_id = os.environ["B2_TEST_PROJECT_ID"]
    with tempfile.TemporaryDirectory(prefix="b2-workspace-integration-") as temporary:
        base = Path(temporary)
        source = base / "source"
        restored_v1 = base / "restored-v1"
        restored_v2 = base / "restored-v2"
        source.mkdir()

        initial = {
            "README.md": b"# Synthetic B2 workspace\n",
            "src/main.py": b"def main():\n    return 'version one'\n",
            "config/settings.json": json.dumps({"mode": "test", "enabled": True}, sort_keys=True).encode(),
        }
        updated = {
            "README.md": b"# Synthetic B2 workspace\n\nRecovered from B2.\n",
            "src/main.py": b"def main():\n    return 'version two'\n",
            "config/settings.json": json.dumps({"mode": "test", "enabled": False}, sort_keys=True).encode(),
        }

        writer = B2Workspace.from_env(project_id, source)
        created_keys: set[str] = {writer.manifest_key}
        try:
            for relative, content in initial.items():
                target = source / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
                created_keys.add(f"{writer.prefix_root}/objects/{digest(content)}")

            expected_v1 = writer.local_snapshot()
            metrics_v1 = writer.publish()
            if metrics_v1["files"] != len(initial):
                raise AssertionError(f"expected {len(initial)} uploaded files, got {metrics_v1['files']}")
            manifest_v1 = writer._get_manifest()
            if set(manifest_v1["files"]) != set(initial):
                raise AssertionError("published manifest file list does not match the synthetic project")
            for relative, content in initial.items():
                entry = manifest_v1["files"][relative]
                if entry["sha256"] != digest(content) or entry["size"] != len(content):
                    raise AssertionError(f"manifest checksum/size mismatch: {relative}")
            print("PASS: project files uploaded and manifest/checksums verified")

            reader_v1 = B2Workspace.from_env(project_id, restored_v1)
            restored_count_v1 = reader_v1.restore()
            if restored_count_v1 != len(initial) or reader_v1.local_snapshot() != expected_v1:
                raise AssertionError("first restore did not reproduce the exact project snapshot")
            print("PASS: fresh workspace restored every file with matching checksums")

            for relative, content in updated.items():
                target = source / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
                created_keys.add(f"{writer.prefix_root}/objects/{digest(content)}")
            expected_v2 = writer.local_snapshot()
            metrics_v2 = writer.publish()
            if metrics_v2["files"] != len(updated):
                raise AssertionError("updated snapshot file count is incorrect")
            print("PASS: updated project snapshot published")

            reader_v2 = B2Workspace.from_env(project_id, restored_v2)
            restored_count_v2 = reader_v2.restore()
            if restored_count_v2 != len(updated) or reader_v2.local_snapshot() != expected_v2:
                raise AssertionError("recovery restore did not reproduce the latest project snapshot")
            for relative, content in updated.items():
                if (restored_v2 / relative).read_bytes() != content:
                    raise AssertionError(f"restored file content mismatch: {relative}")
            print("PASS: clean recovery restored latest files byte-for-byte")

        finally:
            # Delete only objects under this unique test project's exact prefix.
            for key in sorted(created_keys):
                writer.client.delete_object(Bucket=writer.bucket, Key=key)
            print("PASS: isolated integration-test objects cleaned up")


if __name__ == "__main__":
    main()

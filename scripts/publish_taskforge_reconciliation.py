from __future__ import annotations

import base64
import gzip
import hashlib
import os
import re
import subprocess
import tempfile
from pathlib import Path

from b2_workspace import B2Workspace

PROJECT_ID = "taskforge-25-step-acceptance-001"
PATCH_PATH = Path(".reconciliation/taskforge-reconciliation.patch.gz.b64")
PATCH_SHA256 = "f7bd8b5c75ed062f37bafe55ecb9a24754a117945e7b86e735092c6bc483afd7"
BASELINE = {
    "pyproject.toml": "820726cdaa526adc363a8e38a47a1c8d7bb4eda60f5b5559d65f5db83391b926",
    "src/taskforge/__init__.py": "7e83382559417730b1e3d5296167ca0308704fafdb459a8a280aef438fb083ba",
    "src/taskforge/__main__.py": "6e4ca82a6105b93d5ac6e888e3bc0b42a4df403f8614d5594da264b319bcb049",
    "src/taskforge/backup.py": "e29627278ddc6c5b531444c974ca6377a5336956c1bde0fb3f2641a1afd5cf98",
    "src/taskforge/cli.py": "5afcd3551cc01fab79eed8a38df793143ee73573a1270f434f968c4af5e78957",
    "src/taskforge/io_transfer.py": "9d91e64fc9a876260247879bfd98f9e744ca243a959ddac0bb1bdd1cafdf9c4d",
    "src/taskforge/models.py": "5dc2bac04c59affd1351956ae4c018fb02b6e7af4fd6b180687908cd5bbdc5a0",
    "src/taskforge/repository.py": "01faffdc2fc7cd5fdb248cde1de06abbeabe70fc15131c428d74bf739b771f8b",
    "src/taskforge/search.py": "9f3024ea2ae75a13da3ccecb3ab2a9a8a52c9a121d129235b538a7c808ce08e6",
    "src/taskforge/storage.py": "68fb9f1829e9eeb7686cff5d6b48173a811296ef927160560047b96dc76583f2",
    "tests/conftest.py": "57bd714f9db7e8ed977f60d35613ef5d7185940a0287c2ea32598092b00677c5",
    "tests/test_backup.py": "b2bef71480cc09fa97445b92f6b8046f3ac0b1424519df084ec2ce8a415db89f",
    "tests/test_io_transfer.py": "e01babd4facdd4775b5fa2b4a5a25e7498a2b3ac45276e13808b420daf15a274",
    "tests/test_models.py": "b2bcdb46c331f66f6a2df4aabf6328c243c5372809a2d37ba8edfe8f0e408982",
    "tests/test_repository.py": "0d122b45225290ed68fe67f9994b01500fc37ffdca1117e814d542521845a996",
    "tests/test_search.py": "b3b6e1caaf96e9da9084daa935b8584a819000cc4c4f4702e93760aaf044e917",
    "tests/test_storage.py": "405f2cbd1ea69d6bd372835e064920b1a0d6532038d07732a4f3f31b7c104a5c",
}
PATCH_FILES = {
    "src/taskforge/cli.py", "src/taskforge/io_transfer.py",
    "src/taskforge/models.py", "src/taskforge/repository.py",
    "src/taskforge/storage.py", "tests/test_io_transfer.py",
    "tests/test_models.py", "tests/test_search.py", "tests/test_storage.py",
}


def snapshot(root: Path) -> dict[str, str]:
    result = {}
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        relative = path.relative_to(root).as_posix()
        if "__pycache__" in path.parts or path.name.endswith(".pyc"):
            continue
        result[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def main() -> None:
    patch_path = Path(os.environ["GITHUB_WORKSPACE"]) / PATCH_PATH
    patch_bytes = base64.b64decode(patch_path.read_text(encoding="ascii"), validate=True)
    if hashlib.sha256(patch_bytes).hexdigest() != PATCH_SHA256:
        raise SystemExit("Reconciliation patch SHA-256 mismatch")
    patch_text = gzip.decompress(patch_bytes).decode("utf-8")
    touched = set(re.findall(r"^\+\+\+ b/(.+)$", patch_text, flags=re.MULTILINE))
    if touched != PATCH_FILES:
        raise SystemExit(f"Patch file allowlist mismatch: {sorted(touched)}")

    with tempfile.TemporaryDirectory(prefix="taskforge-reconcile-") as temporary:
        root = Path(temporary) / "workspace"
        writer = B2Workspace.from_env(PROJECT_ID, root)
        restored = writer.restore()
        actual_baseline = snapshot(root)
        if restored != len(BASELINE) or actual_baseline != BASELINE:
            raise SystemExit("B2 workspace baseline differs from the exact recovered source snapshot")

        applied = subprocess.run(
            ["patch", "-p1", "--batch", "--forward"],
            input=patch_text,
            text=True,
            cwd=root,
            capture_output=True,
            check=False,
        )
        if applied.returncode:
            raise SystemExit(f"Patch application failed:\n{applied.stdout}\n{applied.stderr}")

        compile_result = subprocess.run(
            ["python", "-m", "compileall", "-q", "src", "tests"],
            cwd=root, capture_output=True, text=True, check=False,
        )
        if compile_result.returncode:
            raise SystemExit(f"Compile validation failed:\n{compile_result.stdout}\n{compile_result.stderr}")
        test_result = subprocess.run(
            ["python", "-m", "pytest", "-q"],
            cwd=root, capture_output=True, text=True, check=False,
        )
        print(test_result.stdout, end="")
        if test_result.returncode or not re.search(r"\b188 passed\b", test_result.stdout):
            raise SystemExit(f"Expected all 188 tests to pass:\n{test_result.stderr}")

        expected_snapshot = snapshot(root)
        metrics = writer.publish()
        verify_root = Path(temporary) / "verified"
        reader = B2Workspace.from_env(PROJECT_ID, verify_root)
        verified_count = reader.restore()
        verified_snapshot = snapshot(verify_root)
        if verified_count != len(expected_snapshot) or verified_snapshot != expected_snapshot:
            raise SystemExit("Post-publication B2 restore differs from the tested workspace")

        print(f"PASS: restored exact baseline ({len(BASELINE)} files)")
        print("PASS: patch SHA-256 and path allowlist verified")
        print("PASS: compileall and all 188 TaskForge tests")
        print(f"PASS: published {metrics['files']} files ({metrics['bytes']} bytes) to the project workspace")
        print(f"PASS: independent B2 restore verified {verified_count} files byte-for-byte")
        print("No TaskForge checkpoint files or execution state were changed.")


if __name__ == "__main__":
    main()

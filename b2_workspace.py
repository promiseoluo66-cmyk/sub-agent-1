"""Durable, task-independent project workspaces backed by Backblaze B2.

The workspace manifest is the commit point. File objects are content-addressed and
uploaded before the manifest is replaced, so an interrupted upload cannot publish a
partially updated workspace snapshot.
"""
from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import re
import tempfile
import shutil
import time
from pathlib import Path, PurePosixPath

from runtime_budget import RuntimeBudgetExpired

SCHEMA_VERSION = 1
PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
SHA256_RE = re.compile(r"^[a-f0-9]{64}$")
MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_TOTAL_BYTES = 250 * 1024 * 1024
MAX_FILES = 10000
SENSITIVE_NAMES = {
    ".env", ".env.local", ".env.production", ".envrc", ".npmrc", ".pypirc",
    ".netrc", "credentials.json", "secrets.json", "id_rsa", "id_ed25519",
}
SAFE_ENV_TEMPLATES = {".env.example", ".env.sample", ".env.template"}
SENSITIVE_SUFFIXES = {".pem", ".key", ".p12", ".pfx"}
EXCLUDED_PARTS = {".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".venv", "venv", "node_modules", ".next", "dist", "build", ".cache", ".turbo", "coverage", ".terraform", ".aws", ".ssh", ".gnupg"}


class WorkspaceError(RuntimeError):
    """B2 workspace configuration, integrity, or transfer failure."""


def _safe_project_id(value):
    if not isinstance(value, str) or not PROJECT_ID_RE.fullmatch(value):
        raise WorkspaceError("project_id must be a safe opaque identifier")
    return value


def requires_legacy_migration(state):
    """Keep a pre-project_id migration pending across failed B2 configuration attempts."""
    return (
        isinstance(state, dict)
        and (
            not state.get("project_id")
            or state.get("legacy_workspace_migration_pending") is True
        )
    )


def is_sensitive_project_path(value):
    name = PurePosixPath(str(value)).name.lower()
    if name in SENSITIVE_NAMES or name.startswith(("credentials.", "secrets.")):
        return True
    if name.startswith(".env.") and name not in SAFE_ENV_TEMPLATES:
        return True
    return PurePosixPath(name).suffix in SENSITIVE_SUFFIXES


def is_reserved_workspace_path(value):
    """Return whether a path belongs to runtime/cache storage or contains credentials."""
    pure = PurePosixPath(str(value).replace("\\", "/"))
    return any(part in EXCLUDED_PARTS for part in pure.parts) or is_sensitive_project_path(value)


def validate_workspace_changes(before_snapshot, after_snapshot, allowed_paths):
    """Reject any workspace file changes outside the task's planned deliverables."""
    before_snapshot = before_snapshot if isinstance(before_snapshot, dict) else {}
    after_snapshot = after_snapshot if isinstance(after_snapshot, dict) else {}
    allowed = set(allowed_paths)
    changed = {
        path for path in set(before_snapshot) | set(after_snapshot)
        if before_snapshot.get(path) != after_snapshot.get(path)
    }
    unexpected = sorted(changed - allowed)
    if unexpected:
        raise WorkspaceError(
            "Builder or verification changed files outside planned deliverables: "
            + ", ".join(unexpected[:20])
        )
    return changed


def _safe_relative_path(value):
    if not isinstance(value, str) or not value or "\x00" in value or "\\" in value:
        raise WorkspaceError("workspace manifest contains an invalid file path")
    pure = PurePosixPath(value)
    if pure.is_absolute() or any(part in ("", ".", "..") for part in value.split("/")):
        raise WorkspaceError("workspace manifest contains an unsafe file path")
    if re.match(r"^[A-Za-z]:", value):
        raise WorkspaceError("workspace manifest contains a drive-qualified path")
    if any(part in EXCLUDED_PARTS for part in pure.parts) or is_sensitive_project_path(value):
        raise WorkspaceError("workspace manifest contains a protected or sensitive file path")
    return pure.as_posix()


def _check_deadline(deadline):
    if deadline is not None and time.monotonic() >= deadline:
        raise RuntimeBudgetExpired(
            "worker runtime deadline reached during B2 transfer; checkpoint and resume in the next run"
        )


def _not_found(exc):
    response = getattr(exc, "response", {})
    error = response.get("Error", {}) if isinstance(response, dict) else {}
    metadata = response.get("ResponseMetadata", {}) if isinstance(response, dict) else {}
    return str(error.get("Code", "")) in {"NoSuchKey", "NotFound", "404"} or metadata.get("HTTPStatusCode") == 404


class B2Workspace:
    """Mirror one project workspace to an isolated B2 manifest prefix."""

    def __init__(self, client, bucket, project_id, root, prefix="projects"):
        if not isinstance(bucket, str) or not bucket.strip():
            raise WorkspaceError("B2_BUCKET is required")
        self.client = client
        self.bucket = bucket.strip()
        self.project_id = _safe_project_id(project_id)
        self.root = Path(root).resolve()
        self.prefix_root = f"{prefix.strip('/')}/{self.project_id}/workspace"
        self.manifest_key = f"{self.prefix_root}/manifest.json"
        self.manifest = {"schema_version": SCHEMA_VERSION, "project_id": self.project_id, "files": {}}

    @classmethod
    def from_env(cls, project_id, root, client=None):
        endpoint = os.environ.get("B2_ENDPOINT", "").strip().rstrip("/")
        access_key = os.environ.get("B2_ACCESS_KEY_ID", "").strip()
        secret_key = os.environ.get("B2_SECRET_ACCESS_KEY", "").strip()
        bucket = os.environ.get("B2_BUCKET", "").strip()
        region = os.environ.get("B2_REGION", "").strip()
        prefix = os.environ.get("B2_PREFIX", "projects").strip() or "projects"

        if not all((endpoint, access_key, secret_key, bucket, region)):
            raise WorkspaceError(
                "B2 is not configured; set B2_ENDPOINT, B2_ACCESS_KEY_ID, "
                "B2_SECRET_ACCESS_KEY, B2_BUCKET, and B2_REGION"
            )
        from urllib.parse import urlparse
        parsed_endpoint = urlparse(endpoint)
        if (
            parsed_endpoint.scheme != "https"
            or not parsed_endpoint.netloc
            or parsed_endpoint.path not in ("", "/")
            or parsed_endpoint.query
            or parsed_endpoint.fragment
        ):
            raise WorkspaceError("B2_ENDPOINT must be an HTTPS S3 endpoint without a path")
        if not re.fullmatch(r"[a-z0-9-]{3,64}", region):
            raise WorkspaceError("B2_REGION contains an invalid region identifier")
        if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket):
            raise WorkspaceError("B2_BUCKET contains an invalid bucket name")

        if client is None:
            try:
                import boto3
                from botocore.config import Config
            except ImportError as exc:
                raise WorkspaceError("boto3 and botocore are required for the B2 workspace adapter") from exc
            client = boto3.client(
                "s3",
                endpoint_url=endpoint,
                aws_access_key_id=access_key,
                aws_secret_access_key=secret_key,
                region_name=region,
                config=Config(
                    signature_version="s3v4",
                    connect_timeout=10,
                    read_timeout=30,
                    retries={"max_attempts": 2, "mode": "standard"},
                    s3={"addressing_style": "path"},
                ),
            )
        prefix_parts = prefix.strip("/").split("/")
        if not prefix_parts or any(part in {"", ".", ".."} or not re.fullmatch(r"[A-Za-z0-9._-]+", part) for part in prefix_parts):
            raise WorkspaceError("B2_PREFIX contains an unsafe path segment")
        return cls(client, bucket, project_id, root, "/".join(prefix_parts))

    def _get_manifest(self, deadline=None):
        _check_deadline(deadline)
        try:
            response = self.client.get_object(Bucket=self.bucket, Key=self.manifest_key)
            _check_deadline(deadline)
        except RuntimeBudgetExpired:
            raise
        except Exception as exc:
            if _not_found(exc):
                return {"schema_version": SCHEMA_VERSION, "project_id": self.project_id, "files": {}}
            raise WorkspaceError(f"unable to read B2 workspace manifest: {type(exc).__name__}") from exc
        try:
            raw_manifest = response["Body"].read(5 * 1024 * 1024 + 1)
            _check_deadline(deadline)
            if len(raw_manifest) > 5 * 1024 * 1024:
                raise WorkspaceError("B2 workspace manifest exceeds the 5 MiB limit")
            document = json.loads(raw_manifest.decode("utf-8"))
        except (KeyError, UnicodeError, ValueError, AttributeError) as exc:
            raise WorkspaceError("B2 workspace manifest is unreadable JSON") from exc
        if not isinstance(document, dict) or document.get("schema_version") != SCHEMA_VERSION:
            raise WorkspaceError("unsupported or invalid B2 workspace manifest schema")
        if document.get("project_id") != self.project_id or not isinstance(document.get("files"), dict):
            raise WorkspaceError("B2 workspace manifest identity or files map is invalid")
        if len(document["files"]) > MAX_FILES:
            raise WorkspaceError("B2 workspace manifest exceeds the file-count limit")
        validated = {}
        total = 0
        for raw_path, entry in document["files"].items():
            path = _safe_relative_path(raw_path)
            if not isinstance(entry, dict):
                raise WorkspaceError(f"invalid manifest entry for {path}")
            digest = entry.get("sha256")
            size = entry.get("size")
            if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest):
                raise WorkspaceError(f"invalid content hash for {path}")
            if type(size) is not int or size < 0 or size > MAX_FILE_BYTES:
                raise WorkspaceError(f"invalid file size for {path}")
            expected_key = f"{self.prefix_root}/objects/{digest}"
            if entry.get("key") != expected_key:
                raise WorkspaceError(f"invalid object key for {path}")
            total += size
            validated[path] = {"key": expected_key, "sha256": digest, "size": size}
        if total > MAX_TOTAL_BYTES:
            raise WorkspaceError("B2 workspace manifest exceeds the total-size limit")
        path_set = set(validated)
        for path in path_set:
            parent = PurePosixPath(path).parent
            while str(parent) != ".":
                if str(parent) in path_set:
                    raise WorkspaceError("B2 workspace manifest contains file/directory path conflicts")
                parent = parent.parent
        return {"schema_version": SCHEMA_VERSION, "project_id": self.project_id, "files": validated}

    def restore(self, deadline=None):
        """Restore a committed snapshot transactionally; partial downloads never enter the live root."""
        self.root.parent.mkdir(parents=True, exist_ok=True)
        if self.root.is_symlink() or (self.root.exists() and not self.root.is_dir()):
            raise WorkspaceError("workspace restore root must be a real directory")
        if self.root.exists() and any(self.root.iterdir()):
            raise WorkspaceError("workspace restore requires an empty local workspace directory")
        manifest = self._get_manifest(deadline=deadline)
        _check_deadline(deadline)
        stage = Path(tempfile.mkdtemp(prefix=f".{self.root.name}.restore-", dir=str(self.root.parent)))
        try:
            for relative, entry in sorted(manifest["files"].items()):
                _check_deadline(deadline)
                destination = stage / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                try:
                    response = self.client.get_object(Bucket=self.bucket, Key=entry["key"])
                    body = response["Body"].read(MAX_FILE_BYTES + 1)
                    _check_deadline(deadline)
                except RuntimeBudgetExpired:
                    raise
                except Exception as exc:
                    raise WorkspaceError(f"unable to download workspace file {relative}: {type(exc).__name__}") from exc
                if len(body) != entry["size"] or hashlib.sha256(body).hexdigest() != entry["sha256"]:
                    raise WorkspaceError(f"workspace file integrity check failed: {relative}")
                fd, temporary = tempfile.mkstemp(prefix=f".{destination.name}.", suffix=".tmp", dir=str(destination.parent))
                try:
                    with os.fdopen(fd, "wb") as stream:
                        stream.write(body)
                        stream.flush()
                        os.fsync(stream.fileno())
                    os.replace(temporary, destination)
                finally:
                    if os.path.exists(temporary):
                        os.unlink(temporary)
            _check_deadline(deadline)
            if self.root.exists():
                self.root.rmdir()
            os.replace(stage, self.root)
            self.manifest = manifest
            return len(manifest["files"])
        except Exception:
            shutil.rmtree(stage, ignore_errors=True)
            raise

    def _local_files(self):
        files = {}
        total = 0
        for current, dirs, names in os.walk(self.root, followlinks=False):
            base = Path(current)
            symlink_dirs = [name for name in dirs if (base / name).is_symlink()]
            if symlink_dirs:
                raise WorkspaceError(
                    "workspace contains symlink directories: " + ", ".join(sorted(symlink_dirs))
                )
            dirs[:] = sorted(name for name in dirs if name not in EXCLUDED_PARTS)
            for name in sorted(names):
                path = base / name
                relative = path.relative_to(self.root).as_posix()
                if is_sensitive_project_path(relative):
                    raise WorkspaceError(f"workspace contains a protected or sensitive file: {relative}")
                if path.is_symlink() or not path.is_file():
                    raise WorkspaceError(f"workspace contains a non-regular file: {relative}")
                relative = _safe_relative_path(relative)
                size = path.stat().st_size
                if size > MAX_FILE_BYTES:
                    raise WorkspaceError(f"workspace file exceeds {MAX_FILE_BYTES} bytes: {relative}")
                total += size
                if total > MAX_TOTAL_BYTES:
                    raise WorkspaceError(f"workspace exceeds {MAX_TOTAL_BYTES} bytes")
                files[relative] = path
                if len(files) > MAX_FILES:
                    raise WorkspaceError(f"workspace exceeds {MAX_FILES} files")
        return files

    def local_snapshot(self):
        """Return hashes for all current regular workspace files."""
        snapshot = {}
        for relative, path in self._local_files().items():
            snapshot[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
        return snapshot

    def publish(self, deadline=None):
        """Upload immutable objects before the manifest commit; expiry leaves the prior snapshot active."""
        _check_deadline(deadline)
        files = self._local_files()
        entries = {}
        previous = self.manifest.get("files", {})
        for relative, path in sorted(files.items()):
            _check_deadline(deadline)
            body = path.read_bytes()
            _check_deadline(deadline)
            if len(body) > MAX_FILE_BYTES:
                raise WorkspaceError(f"workspace file grew beyond the size limit: {relative}")
            digest = hashlib.sha256(body).hexdigest()
            old = previous.get(relative, {})
            object_key = f"{self.prefix_root}/objects/{digest}"
            if old.get("sha256") != digest:
                content_type = mimetypes.guess_type(relative)[0] or "application/octet-stream"
                try:
                    self.client.put_object(
                        Bucket=self.bucket,
                        Key=object_key,
                        Body=body,
                        ContentType=content_type,
                        Metadata={"sha256": digest},
                    )
                    _check_deadline(deadline)
                except RuntimeBudgetExpired:
                    raise
                except Exception as exc:
                    raise WorkspaceError(f"unable to upload workspace file {relative}: {type(exc).__name__}") from exc
            entries[relative] = {"key": object_key, "sha256": digest, "size": len(body)}
        document = {
            "schema_version": SCHEMA_VERSION,
            "project_id": self.project_id,
            "files": entries,
        }
        encoded = json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        _check_deadline(deadline)
        try:
            self.client.put_object(
                Bucket=self.bucket,
                Key=self.manifest_key,
                Body=encoded,
                ContentType="application/json",
            )
        except Exception as exc:
            raise WorkspaceError(f"unable to publish B2 workspace manifest: {type(exc).__name__}") from exc
        # The manifest is the commit point. Update local state immediately after its successful write.
        self.manifest = document
        old_keys = {item["key"] for item in previous.values() if isinstance(item, dict) and item.get("key")}
        new_keys = {item["key"] for item in entries.values()}
        obsolete = sorted(old_keys - new_keys)
        cleanup_failures = 0
        for offset in range(0, len(obsolete), 1000):
            if deadline is not None and time.monotonic() >= deadline:
                cleanup_failures += len(obsolete[offset:])
                break
            batch = obsolete[offset:offset + 1000]
            try:
                response = self.client.delete_objects(
                    Bucket=self.bucket,
                    Delete={"Objects": [{"Key": key} for key in batch], "Quiet": True},
                )
                cleanup_failures += len(response.get("Errors", []))
            except Exception:
                # The manifest is already committed; stale immutable blobs are a
                # storage-cleanup issue, not a failed workspace publication.
                cleanup_failures += len(batch)
        return {
            "files": len(entries),
            "bytes": sum(item["size"] for item in entries.values()),
            "cleanup_failures": cleanup_failures,
        }


def migrate_legacy_checkout(workspace, state, repo_root="."):
    """Import only a legacy task's project directories/files into an empty B2 workspace.

    Older worker runs wrote generated deliverables into the checkout. This one-time
    bridge is enabled only for task states that predate project_id. Worker control
    files and state are deliberately never copied.
    """
    if workspace.manifest.get("files"):
        return 0
    if not isinstance(state, dict) or not isinstance(state.get("steps"), list):
        return 0
    root = Path(repo_root).resolve()
    directories = set()
    direct_files = set()
    for step in state["steps"]:
        if not isinstance(step, dict):
            continue
        candidates = [step.get("target_file")]
        context_files = step.get("context_files", [])
        if isinstance(context_files, list):
            candidates.extend(context_files)
        for value in candidates:
            if not isinstance(value, str):
                continue
            try:
                relative = _safe_relative_path(value)
            except WorkspaceError:
                continue
            parts = PurePosixPath(relative).parts
            if not parts or parts[0] in {"state", ".github", ".git", "__pycache__"}:
                continue
            if relative in {"state.json", "state.json.tmp", "repo_map.md", "done.md"}:
                continue
            if len(parts) > 1:
                directories.add(parts[0])
            else:
                direct_files.add(relative)

    candidates = set(direct_files)
    for directory in sorted(directories):
        folder = root / directory
        if not folder.is_dir() or folder.is_symlink():
            continue
        for current, dirs, names in os.walk(folder, followlinks=False):
            base = Path(current)
            dirs[:] = sorted(
                name for name in dirs
                if name not in EXCLUDED_PARTS and not (base / name).is_symlink()
            )
            for name in names:
                source = base / name
                if source.is_symlink() or not source.is_file():
                    continue
                candidates.add(source.relative_to(root).as_posix())

    copied = 0
    total = 0
    for relative in sorted(candidates):
        try:
            relative = _safe_relative_path(relative)
        except WorkspaceError:
            continue
        if relative in {"state.json", "state.json.tmp", "repo_map.md", "done.md"}:
            continue
        source = root / relative
        if source.is_symlink() or not source.is_file():
            continue
        resolved = source.resolve()
        try:
            resolved.relative_to(root)
        except ValueError:
            continue
        body = source.read_bytes()
        if len(body) > MAX_FILE_BYTES:
            raise WorkspaceError(f"legacy project file exceeds the size limit: {relative}")
        total += len(body)
        if total > MAX_TOTAL_BYTES or copied >= MAX_FILES:
            raise WorkspaceError("legacy project import exceeds workspace limits")
        destination = workspace.root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists():
            continue
        fd, temporary = tempfile.mkstemp(prefix=f".{destination.name}.", suffix=".tmp", dir=str(destination.parent))
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(body)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, destination)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        copied += 1
    return copied

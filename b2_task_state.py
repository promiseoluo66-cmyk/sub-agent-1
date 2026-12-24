"""Private, immutable B2 checkpoints for worker execution state.

Project deliverables remain in the separate B2 workspace adapter. This module stores
only orchestration state and publishes a small pointer after a complete snapshot.
"""
import hashlib
import json
import re
import os
from pathlib import Path

from b2_workspace import B2Workspace, WorkspaceError

SCHEMA_VERSION = 1
MAX_CHECKPOINT_BYTES = 20 * 1024 * 1024
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def _validate_id(value, label):
    if not isinstance(value, str) or not _SAFE_ID.fullmatch(value) or value in {".", ".."}:
        raise WorkspaceError(f"{label} must contain only safe filename characters")
    return value


class B2TaskState:
    """Persist task snapshots privately and atomically publish the active pointer."""

    def __init__(self, client, bucket, project_id, prefix="projects"):
        self.client = client
        self.bucket = bucket
        self.project_id = _validate_id(project_id, "project_id")
        parts = prefix.strip("/").split("/")
        if not parts or any(not _SAFE_ID.fullmatch(part) or part in {".", ".."} for part in parts):
            raise WorkspaceError("B2 task-state prefix is invalid")
        self.root = "/".join(parts + [self.project_id, "state"])
        self.current_key = f"{self.root}/current.json"

    @classmethod
    def from_env(cls, project_id):
        # Reuse the existing validated B2 credentials, endpoint, and boto3 client.
        workspace = B2Workspace.from_env(
            project_id, Path.cwd() / ".b2-task-state-client-unused"
        )
        return cls(workspace.client, workspace.bucket, project_id, os.environ.get("B2_PREFIX", "projects"))

    def _task_prefix(self, task_id):
        return f"{self.root}/tasks/{_validate_id(task_id, 'task_id')}"

    def _read_json(self, key):
        try:
            response = self.client.get_object(Bucket=self.bucket, Key=key)
        except Exception as exc:
            response_data = getattr(exc, "response", {})
            error = response_data.get("Error", {}) if isinstance(response_data, dict) else {}
            status = response_data.get("ResponseMetadata", {}).get("HTTPStatusCode") if isinstance(response_data, dict) else None
            if error.get("Code") in {"NoSuchKey", "NotFound", "404"} or status == 404:
                return None
            raise WorkspaceError(f"unable to read B2 task checkpoint: {type(exc).__name__}") from exc
        try:
            body = response["Body"].read(MAX_CHECKPOINT_BYTES + 1)
            if len(body) > MAX_CHECKPOINT_BYTES:
                raise WorkspaceError("B2 task checkpoint exceeds the 20 MiB limit")
            document = json.loads(body.decode("utf-8"))
            if not isinstance(document, dict):
                raise WorkspaceError("B2 task checkpoint must be a JSON object")
            return document
        except WorkspaceError:
            raise
        except Exception as exc:
            raise WorkspaceError(f"invalid B2 task checkpoint: {type(exc).__name__}") from exc

    def _load_pointer(self, pointer_key, expected_task_id=None):
        pointer = self._read_json(pointer_key)
        if pointer is None:
            return None
        if pointer.get("schema_version") != SCHEMA_VERSION:
            raise WorkspaceError("unsupported B2 task checkpoint pointer version")
        task_id = _validate_id(pointer.get("task_id"), "task_id")
        if expected_task_id is not None and task_id != expected_task_id:
            raise WorkspaceError("B2 task checkpoint pointer references a different task")
        object_key = pointer.get("snapshot_key")
        digest = pointer.get("sha256")
        expected_prefix = self._task_prefix(task_id) + "/snapshots/"
        if not isinstance(object_key, str) or not object_key.startswith(expected_prefix):
            raise WorkspaceError("B2 task checkpoint pointer contains an unsafe snapshot key")
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise WorkspaceError("B2 task checkpoint pointer contains an invalid digest")
        snapshot = self._read_json(object_key)
        if snapshot is None:
            raise WorkspaceError("B2 task checkpoint snapshot is missing")
        encoded = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        if hashlib.sha256(encoded).hexdigest() != digest:
            raise WorkspaceError("B2 task checkpoint integrity check failed")
        if snapshot.get("task_id") != task_id or snapshot.get("project_id") != self.project_id:
            raise WorkspaceError("B2 task checkpoint identity does not match its storage path")
        return snapshot

    def load_current(self):
        return self._load_pointer(self.current_key)

    def load_task(self, task_id):
        task_id = _validate_id(task_id, "task_id")
        return self._load_pointer(f"{self._task_prefix(task_id)}/current.json", task_id)

    def save(self, snapshot):
        if not isinstance(snapshot, dict):
            raise WorkspaceError("task checkpoint must be an object")
        task_id = _validate_id(snapshot.get("task_id"), "task_id")
        if snapshot.get("project_id") != self.project_id:
            raise WorkspaceError("task checkpoint project_id does not match its B2 namespace")
        encoded = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        if len(encoded) > MAX_CHECKPOINT_BYTES:
            raise WorkspaceError("task checkpoint exceeds the 20 MiB limit")
        digest = hashlib.sha256(encoded).hexdigest()
        task_prefix = self._task_prefix(task_id)
        snapshot_key = f"{task_prefix}/snapshots/{digest}.json"
        pointer = {
            "schema_version": SCHEMA_VERSION,
            "task_id": task_id,
            "snapshot_key": snapshot_key,
            "sha256": digest,
        }
        pointer_bytes = json.dumps(pointer, sort_keys=True, separators=(",", ":")).encode("utf-8")
        try:
            self.client.put_object(
                Bucket=self.bucket, Key=snapshot_key, Body=encoded,
                ContentType="application/json",
            )
            # Commit point: readers only see this snapshot after the immutable object exists.
            self.client.put_object(
                Bucket=self.bucket, Key=f"{task_prefix}/current.json",
                Body=pointer_bytes, ContentType="application/json",
            )
            self.client.put_object(
                Bucket=self.bucket, Key=self.current_key,
                Body=pointer_bytes, ContentType="application/json",
            )
        except Exception as exc:
            raise WorkspaceError(f"unable to persist B2 task checkpoint: {type(exc).__name__}") from exc
        return pointer

"""JSON-backed task storage for the task-list CLI.

This module is intentionally self-contained and relies only on the Python
standard library.  It owns the on-disk format, input validation, and the
``add`` / ``list`` / ``complete`` operations used by ``cli.py``.

On-disk format
--------------
The store file is a UTF-8 encoded JSON array of task objects::

    [
      {
        "id": 1,
        "title": "Write the report",
        "done": false,
        "created_at": "2024-01-01T00:00:00+00:00",
        "completed_at": null
      }
    ]

An empty or whitespace-only file is treated as an empty task list.  A file
that is not valid JSON, or whose top-level value is not a list, raises
:class:`StorageError`.  A missing file is treated as an empty task list and
is created on the first write.
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

__all__ = [
    "DEFAULT_STORE_PATH",
    "MAX_TITLE_LENGTH",
    "TaskStoreError",
    "ValidationError",
    "StorageError",
    "TaskNotFoundError",
    "validate_title",
    "validate_task_id",
    "load_tasks",
    "save_tasks",
    "add_task",
    "list_tasks",
    "get_task",
    "complete_task",
]

DEFAULT_STORE_PATH = "tasks.json"
MAX_TITLE_LENGTH = 200

PathLike = Union[str, "os.PathLike[str]"]


class TaskStoreError(Exception):
    """Base class for every error raised by this module."""


class ValidationError(TaskStoreError, ValueError):
    """Raised when user supplied input fails validation."""


class StorageError(TaskStoreError):
    """Raised when the backing JSON file cannot be read or written."""


class TaskNotFoundError(TaskStoreError, LookupError):
    """Raised when a requested task id does not exist in the store."""


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _resolve_path(path: Optional[PathLike]) -> Path:
    """Return the store path as a :class:`pathlib.Path`."""
    if path is None:
        return Path(DEFAULT_STORE_PATH)
    return Path(path)


def _utc_now() -> str:
    """Return the current UTC time as an ISO-8601 string."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _validate_record(record: Any, index: int) -> Dict[str, Any]:
    """Validate a single task record loaded from disk."""
    if not isinstance(record, dict):
        raise StorageError(f"Task at index {index} must be a JSON object.")

    task_id = record.get("id")
    if isinstance(task_id, bool) or not isinstance(task_id, int) or task_id <= 0:
        raise StorageError(
            f"Task at index {index} has an invalid 'id'; "
            "expected a positive integer."
        )

    title = record.get("title")
    if not isinstance(title, str) or not title.strip():
        raise StorageError(
            f"Task at index {index} has an invalid 'title'; "
            "expected a non-empty string."
        )

    done = record.get("done", False)
    if not isinstance(done, bool):
        raise StorageError(
            f"Task at index {index} has an invalid 'done' flag; "
            "expected a boolean."
        )

    created_at = record.get("created_at")
    if created_at is not None and not isinstance(created_at, str):
        raise StorageError(
            f"Task at index {index} has an invalid 'created_at'; "
            "expected a string or null."
        )

    completed_at = record.get("completed_at")
    if completed_at is not None and not isinstance(completed_at, str):
        raise StorageError(
            f"Task at index {index} has an invalid 'completed_at'; "
            "expected a string or null."
        )

    return {
        "id": task_id,
        "title": title.strip(),
        "done": done,
        "created_at": created_at or "",
        "completed_at": completed_at,
    }


def _check_unique_ids(tasks: List[Dict[str, Any]]) -> None:
    """Raise :class:`StorageError` when two tasks share the same id."""
    seen = set()
    for task in tasks:
        task_id = task["id"]
        if task_id in seen:
            raise StorageError(f"Duplicate task id {task_id} in task store.")
        seen.add(task_id)


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def validate_title(title: Any) -> str:
    """Validate and normalise a task title.

    The title must be a non-empty string once surrounding whitespace has been
    removed, and must not exceed :data:`MAX_TITLE_LENGTH` characters.
    """
    if not isinstance(title, str):
        raise ValidationError("Task title must be a string.")

    cleaned = title.strip()
    if not cleaned:
        raise ValidationError("Task title must not be empty.")
    if len(cleaned) > MAX_TITLE_LENGTH:
        raise ValidationError(
            f"Task title must be at most {MAX_TITLE_LENGTH} characters "
            f"(got {len(cleaned)})."
        )
    return cleaned


def validate_task_id(task_id: Any) -> int:
    """Validate a task identifier."""
    if isinstance(task_id, bool) or not isinstance(task_id, int):
        raise ValidationError("Task id must be an integer.")
    if task_id <= 0:
        raise ValidationError("Task id must be a positive integer.")
    return task_id


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------


def load_tasks(path: Optional[PathLike] = None) -> List[Dict[str, Any]]:
    """Load and validate every task from ``path``.

    Returns an empty list when the file does not exist or is blank.
    """
    store = _resolve_path(path)

    if not store.exists():
        return []

    try:
        raw = store.read_text(encoding="utf-8")
    except OSError as exc:
        raise StorageError(f"Could not read task store '{store}': {exc}") from exc

    if not raw.strip():
        return []

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise StorageError(
            f"Malformed JSON in task store '{store}': {exc.msg} "
            f"(line {exc.lineno}, column {exc.colno})."
        ) from exc

    if not isinstance(data, list):
        raise StorageError(
            f"Task store '{store}' must contain a JSON array of tasks, "
            f"got {type(data).__name__}."
        )

    tasks = [_validate_record(item, index) for index, item in enumerate(data)]
    _check_unique_ids(tasks)
    return tasks


def save_tasks(tasks: List[Dict[str, Any]], path: Optional[PathLike] = None) -> None:
    """Validate ``tasks`` and atomically write them to ``path``.

    The write goes to a temporary file in the same directory and is then moved
    into place with :func:`os.replace`, so a crash cannot leave a partially
    written store behind.
    """
    store = _resolve_path(path)

    if not isinstance(tasks, list):
        raise StorageError("Tasks to save must be a list.")

    validated = [_validate_record(item, index) for index, item in enumerate(tasks)]
    _check_unique_ids(validated)

    payload = json.dumps(validated, indent=2, ensure_ascii=False) + "\n"

    parent = store.parent
    tmp_name: Optional[str] = None
    try:
        parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{store.name}.", suffix=".tmp", dir=str(parent)
        )
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, str(store))
    except OSError as exc:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        raise StorageError(f"Could not write task store '{store}': {exc}") from exc


# ---------------------------------------------------------------------------
# Operations
# ---------------------------------------------------------------------------


def add_task(title: str, path: Optional[PathLike] = None) -> Dict[str, Any]:
    """Create a new task, persist it, and return the stored record."""
    cleaned = validate_title(title)
    tasks = load_tasks(path)

    next_id = max((task["id"] for task in tasks), default=0) + 1
    task: Dict[str, Any] = {
        "id": next_id,
        "title": cleaned,
        "done": False,
        "created_at": _utc_now(),
        "completed_at": None,
    }
    tasks.append(task)
    save_tasks(tasks, path)
    return task


def list_tasks(
    path: Optional[PathLike] = None, include_completed: bool = True
) -> List[Dict[str, Any]]:
    """Return tasks in insertion order, optionally hiding completed ones."""
    tasks = load_tasks(path)
    if include_completed:
        return tasks
    return [task for task in tasks if not task["done"]]


def get_task(task_id: int, path: Optional[PathLike] = None) -> Dict[str, Any]:
    """Return the task with ``task_id`` or raise :class:`TaskNotFoundError`."""
    tid = validate_task_id(task_id)
    for task in load_tasks(path):
        if task["id"] == tid:
            return task
    raise TaskNotFoundError(f"No task with id {tid}.")


def complete_task(task_id: int, path: Optional[PathLike] = None) -> Dict[str, Any]:
    """Mark a task as done and return it.

    Completing an already completed task is idempotent: the existing record is
    returned unchanged and no write occurs.
    """
    tid = validate_task_id(task_id)
    tasks = load_tasks(path)

    for task in tasks:
        if task["id"] == tid:
            if not task["done"]:
                task["done"] = True
                task["completed_at"] = _utc_now()
                save_tasks(tasks, path)
            return task

    raise TaskNotFoundError(f"No task with id {tid}.")


# Backwards-compatible object-oriented interface used by the acceptance tests.
# The module-level functions remain the canonical implementation.
StoreError = StorageError


class TaskStore:
    """Convenience wrapper around the module-level task store operations."""

    def __init__(self, path: Optional[PathLike] = None) -> None:
        self.path = _resolve_path(path)

    def add(self, title: str) -> Dict[str, Any]:
        return add_task(title, self.path)

    def list(self, include_done: bool = True) -> List[Dict[str, Any]]:
        return list_tasks(self.path, include_completed=include_done)

    def complete(self, task_id: int) -> Dict[str, Any]:
        return complete_task(task_id, self.path)


# ---------------------------------------------------------------------------
# Object-oriented facade
# ---------------------------------------------------------------------------

# Compatibility name used by callers that prefer a store-specific exception.
StoreError = StorageError


class TaskStore:
    """Convenience facade that binds task operations to one JSON file."""

    def __init__(self, path: Optional[PathLike] = None) -> None:
        self.path = _resolve_path(path)

    def add(self, title: str) -> Dict[str, Any]:
        return add_task(title, self.path)

    def list(self, include_done: bool = True) -> List[Dict[str, Any]]:
        return list_tasks(self.path, include_completed=include_done)

    def get(self, task_id: int) -> Dict[str, Any]:
        return get_task(task_id, self.path)

    def complete(self, task_id: int) -> Dict[str, Any]:
        return complete_task(task_id, self.path)

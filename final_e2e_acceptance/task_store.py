"""JSON-backed task storage with add/list/complete operations.

No third-party dependencies. All persistence is done through a single JSON
file whose path is supplied by the caller.
"""

from __future__ import annotations

import json
import os
import tempfile
from typing import Any, Dict, List, Optional


class TaskStoreError(Exception):
    """Base error raised by :class:`TaskStore`."""


class InvalidTaskError(TaskStoreError):
    """Raised when task input fails validation."""


class TaskNotFoundError(TaskStoreError):
    """Raised when a task id cannot be resolved."""


class MalformedStoreError(TaskStoreError):
    """Raised when the backing JSON file cannot be parsed."""


class TaskStore:
    """A tiny JSON file backed task store.

    The store keeps a list of task dictionaries of the form::

        {"id": 1, "title": "write tests", "completed": False}

    Malformed or unreadable JSON is treated as an empty store so that a
    corrupted file never crashes the caller; the next write repairs it.
    """

    def __init__(self, path: str) -> None:
        if not isinstance(path, str) or not path.strip():
            raise InvalidTaskError("store path must be a non-empty string")
        self.path = path
        self._tasks: List[Dict[str, Any]] = []
        self._load()

    # ------------------------------------------------------------------
    # Persistence helpers
    # ------------------------------------------------------------------
    def _load(self) -> None:
        """Load tasks from disk, tolerating missing or malformed files."""
        self._tasks = []
        if not os.path.exists(self.path):
            return
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                raw = handle.read()
        except OSError:
            return
        if not raw.strip():
            return
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            # Malformed JSON: start from an empty store.
            return
        if isinstance(data, dict):
            data = data.get("tasks", [])
        if not isinstance(data, list):
            return
        cleaned: List[Dict[str, Any]] = []
        for item in data:
            if not isinstance(item, dict):
                continue
            task_id = item.get("id")
            title = item.get("title")
            if not isinstance(task_id, int) or isinstance(task_id, bool):
                continue
            if not isinstance(title, str) or not title.strip():
                continue
            cleaned.append(
                {
                    "id": task_id,
                    "title": title.strip(),
                    "completed": bool(item.get("completed", False)),
                }
            )
        self._tasks = cleaned

    def _save(self) -> None:
        """Atomically persist the current task list to disk."""
        directory = os.path.dirname(os.path.abspath(self.path))
        if directory and not os.path.isdir(directory):
            os.makedirs(directory, exist_ok=True)
        payload = json.dumps(self._tasks, indent=2, sort_keys=True)
        fd, tmp_path = tempfile.mkstemp(dir=directory or ".", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.write("\n")
            os.replace(tmp_path, self.path)
        except Exception:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise

    # ------------------------------------------------------------------
    # Validation helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _validate_title(title: Any) -> str:
        if not isinstance(title, str):
            raise InvalidTaskError("task title must be a string")
        cleaned = title.strip()
        if not cleaned:
            raise InvalidTaskError("task title must not be empty")
        return cleaned

    def _next_id(self) -> int:
        if not self._tasks:
            return 1
        return max(task["id"] for task in self._tasks) + 1

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def add_task(self, title: str) -> Dict[str, Any]:
        """Add a new task and persist it. Returns the created task."""
        cleaned = self._validate_title(title)
        task = {"id": self._next_id(), "title": cleaned, "completed": False}
        self._tasks.append(task)
        self._save()
        return dict(task)

    def list_tasks(self) -> List[Dict[str, Any]]:
        """Return a copy of all tasks in insertion order."""
        return [dict(task) for task in self._tasks]

    def get_task(self, task_id: int) -> Dict[str, Any]:
        """Return a single task by id."""
        for task in self._tasks:
            if task["id"] == task_id:
                return dict(task)
        raise TaskNotFoundError("no task with id {0}".format(task_id))

    def complete_task(self, task_id: int) -> Dict[str, Any]:
        """Mark a task as completed and persist the change."""
        if not isinstance(task_id, int) or isinstance(task_id, bool):
            raise InvalidTaskError("task id must be an integer")
        for task in self._tasks:
            if task["id"] == task_id:
                task["completed"] = True
                self._save()
                return dict(task)
        raise TaskNotFoundError("no task with id {0}".format(task_id))

    def pending_tasks(self) -> List[Dict[str, Any]]:
        """Return only tasks that are not yet completed."""
        return [dict(task) for task in self._tasks if not task["completed"]]

    def completed_tasks(self) -> List[Dict[str, Any]]:
        """Return only completed tasks."""
        return [dict(task) for task in self._tasks if task["completed"]]

    def clear(self) -> None:
        """Remove all tasks and persist the empty store."""
        self._tasks = []
        self._save()

    def __len__(self) -> int:
        return len(self._tasks)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return "TaskStore(path={0!r}, tasks={1})".format(self.path, len(self._tasks))


def load_store(path: str) -> TaskStore:
    """Convenience factory mirroring the TaskStore constructor."""
    return TaskStore(path)


def _main(argv: Optional[List[str]] = None) -> int:  # pragma: no cover
    """Minimal self-test entry point used by the verification command."""
    import sys

    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print("usage: task_store.py <store-path> [add <title> | list | complete <id>]")
        return 2
    store = TaskStore(args[0])
    if len(args) == 1 or args[1] == "list":
        for task in store.list_tasks():
            print(json.dumps(task, sort_keys=True))
        return 0
    if args[1] == "add" and len(args) >= 3:
        print(json.dumps(store.add_task(" ".join(args[2:])), sort_keys=True))
        return 0
    if args[1] == "complete" and len(args) >= 3:
        try:
            task_id = int(args[2])
        except ValueError:
            print("error: task id must be an integer", file=sys.stderr)
            return 2
        print(json.dumps(store.complete_task(task_id), sort_keys=True))
        return 0
    print("error: unknown command", file=sys.stderr)
    return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_main())

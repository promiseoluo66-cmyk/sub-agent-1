#!/usr/bin/env python3
"""Task Tracker CLI - a small, dependency-free task manager backed by JSON.

Usage:
    python task_tracker.py --file tasks.json list
    python task_tracker.py --file tasks.json add 'Write docs'
    python task_tracker.py --file tasks.json complete 1

Exit codes:
    0  success
    1  runtime error (I/O, validation, unknown command)
    2  command line usage error
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from typing import Any, Dict, List, Optional

DEFAULT_TASKS_FILE = "tasks.json"


class TaskTrackerError(Exception):
    """Base error for all task tracker failures."""


class TaskFileError(TaskTrackerError):
    """Raised when the task file cannot be read, parsed, or written."""


class ValidationError(TaskTrackerError):
    """Raised when task data or user input is invalid."""


class TaskNotFoundError(TaskTrackerError):
    """Raised when a requested task id does not exist."""


def _validate_task(task: Any, index: int) -> Dict[str, Any]:
    """Validate a single task record and return a normalized copy."""
    if not isinstance(task, dict):
        raise TaskFileError(
            "Task at index %d must be an object, got %s."
            % (index, type(task).__name__)
        )

    missing = [key for key in ("id", "title", "completed") if key not in task]
    if missing:
        raise TaskFileError(
            "Task at index %d is missing required field(s): %s."
            % (index, ", ".join(missing))
        )

    task_id = task["id"]
    if isinstance(task_id, bool) or not isinstance(task_id, int) or task_id < 1:
        raise TaskFileError(
            "Task at index %d has an invalid id: %r. "
            "Ids must be positive integers." % (index, task_id)
        )

    title = task["title"]
    if not isinstance(title, str) or not title.strip():
        raise TaskFileError(
            "Task at index %d has an invalid title: %r. "
            "Titles must be non-empty strings." % (index, title)
        )

    completed = task["completed"]
    if not isinstance(completed, bool):
        raise TaskFileError(
            "Task at index %d has an invalid completed flag: %r. "
            "It must be true or false." % (index, completed)
        )

    normalized: Dict[str, Any] = {
        "id": task_id,
        "title": title.strip(),
        "completed": completed,
    }
    for key, value in task.items():
        if key not in normalized:
            normalized[key] = value
    return normalized


def _validate_tasks(data: Any) -> List[Dict[str, Any]]:
    """Validate the top-level task collection."""
    if not isinstance(data, list):
        raise TaskFileError(
            "Task file must contain a JSON array of task objects, "
            "got %s." % type(data).__name__
        )

    tasks = [_validate_task(task, index) for index, task in enumerate(data)]

    seen: Dict[int, int] = {}
    for index, task in enumerate(tasks):
        task_id = task["id"]
        if task_id in seen:
            raise TaskFileError(
                "Duplicate task id %d found at indexes %d and %d."
                % (task_id, seen[task_id], index)
            )
        seen[task_id] = index
    return tasks


def load_tasks(path: str = DEFAULT_TASKS_FILE) -> List[Dict[str, Any]]:
    """Load and validate tasks from a JSON file.

    A missing file is treated as an empty task list. Malformed JSON or
    structurally invalid data raises TaskFileError.
    """
    if not os.path.exists(path):
        return []

    try:
        with open(path, "r", encoding="utf-8") as handle:
            raw = handle.read()
    except OSError as exc:
        raise TaskFileError(
            "Could not read task file '%s': %s" % (path, exc)
        ) from exc
    except UnicodeDecodeError as exc:
        raise TaskFileError(
            "Task file '%s' is not valid UTF-8 text: %s" % (path, exc)
        ) from exc

    if not raw.strip():
        raise TaskFileError(
            "Task file '%s' is empty. Expected a JSON array of tasks." % path
        )

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise TaskFileError(
            "Malformed JSON in '%s' at line %d, column %d: %s"
            % (path, exc.lineno, exc.colno, exc.msg)
        ) from exc

    return _validate_tasks(data)


def save_tasks(tasks: List[Dict[str, Any]], path: str = DEFAULT_TASKS_FILE) -> None:
    """Validate and atomically write tasks to a JSON file."""
    validated = _validate_tasks(tasks)
    directory = os.path.dirname(os.path.abspath(path)) or "."

    try:
        os.makedirs(directory, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(
            prefix=".tasks-", suffix=".tmp", dir=directory
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(validated, handle, indent=2, ensure_ascii=False)
                handle.write("\n")
            os.replace(tmp_path, path)
        except BaseException:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
            raise
    except OSError as exc:
        raise TaskFileError(
            "Could not write task file '%s': %s" % (path, exc)
        ) from exc


def list_tasks(path: str = DEFAULT_TASKS_FILE) -> List[Dict[str, Any]]:
    """Return all tasks from the task file."""
    return load_tasks(path)


def add_task(title: str, path: str = DEFAULT_TASKS_FILE) -> Dict[str, Any]:
    """Add a new task and return it. Existing tasks are preserved."""
    if not isinstance(title, str) or not title.strip():
        raise ValidationError("Task title must be a non-empty string.")

    tasks = load_tasks(path)
    next_id = max((task["id"] for task in tasks), default=0) + 1
    new_task = {"id": next_id, "title": title.strip(), "completed": False}
    tasks.append(new_task)
    save_tasks(tasks, path)
    return new_task


def complete_task(task_id: int, path: str = DEFAULT_TASKS_FILE) -> Dict[str, Any]:
    """Mark a task as completed and return it. Existing tasks are preserved."""
    if isinstance(task_id, bool) or not isinstance(task_id, int) or task_id < 1:
        raise ValidationError(
            "Invalid task id: %r. Ids must be positive integers." % (task_id,)
        )

    tasks = load_tasks(path)
    for task in tasks:
        if task["id"] == task_id:
            task["completed"] = True
            save_tasks(tasks, path)
            return task

    raise TaskNotFoundError("Task with id %d was not found." % task_id)


def format_tasks(tasks: List[Dict[str, Any]]) -> str:
    """Render tasks as a human-readable table."""
    if not tasks:
        return "No tasks found."

    lines = []
    for task in tasks:
        status = "[x]" if task["completed"] else "[ ]"
        lines.append("%3d %s %s" % (task["id"], status, task["title"]))
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="task_tracker.py",
        description="Manage a JSON-backed task list.",
    )
    parser.add_argument(
        "--file",
        default=DEFAULT_TASKS_FILE,
        help="Path to the task JSON file (default: %s)." % DEFAULT_TASKS_FILE,
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("list", help="List all tasks.")

    add_parser = subparsers.add_parser("add", help="Add a new task.")
    add_parser.add_argument("title", help="Title of the new task.")

    complete_parser = subparsers.add_parser(
        "complete", help="Mark a task as completed."
    )
    complete_parser.add_argument("id", type=int, help="Id of the task to complete.")

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "list":
            print(format_tasks(list_tasks(args.file)))
        elif args.command == "add":
            task = add_task(args.title, args.file)
            print("Added task %d: %s" % (task["id"], task["title"]))
        elif args.command == "complete":
            task = complete_task(args.id, args.file)
            print("Completed task %d: %s" % (task["id"], task["title"]))
        else:
            raise ValidationError("Unknown command: %r" % (args.command,))
    except TaskTrackerError as exc:
        print("Error: %s" % exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

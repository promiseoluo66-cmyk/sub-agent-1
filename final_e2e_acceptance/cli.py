#!/usr/bin/env python3
"""Command-line interface for the task store.

Exposes ``add``, ``list`` and ``complete`` subcommands over ``TaskStore``.
Uses only the Python standard library.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

# Allow running this file directly (python3 final_e2e_acceptance/cli.py ...)
# as well as importing it as a module.
_THIS_DIR = Path(__file__).resolve().parent
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))

try:  # pragma: no cover - import style depends on how the module is loaded
    from task_store import TaskStore, TaskStoreError, Task
    from task_store import STATUS_PENDING, STATUS_DONE, DEFAULT_STORE_PATH
    from task_store import format_task_line
    from task_store import validate_title, validate_task_id
    from task_store import normalize_status
    from task_store import load_tasks, save_tasks
    from task_store import add_task, list_tasks, complete_task
    from task_store import ValidationError, MalformedStoreError
    from task_store import TaskNotFoundError, DuplicateTaskError
    from task_store import InvalidTaskIdError, InvalidTitleError
    from task_store import InvalidStatusError, CorruptStoreError
    from task_store import StorageError
    from task_store import TaskStoreError as _TaskStoreErrorAlias
    from task_store import ValidationError as _ValidationErrorAlias
    from task_store import MalformedStoreError as _MalformedStoreErrorAlias
    from task_store import TaskNotFoundError as _TaskNotFoundErrorAlias
    from task_store import DuplicateTaskError as _DuplicateTaskErrorAlias
    from task_store import InvalidTaskIdError as _InvalidTaskIdErrorAlias
    from task_store import InvalidTitleError as _InvalidTitleErrorAlias
    from task_store import InvalidStatusError as _InvalidStatusErrorAlias
    from task_store import CorruptStoreError as _CorruptStoreErrorAlias
    from task_store import StorageError as _StorageErrorAlias
    from task_store import Task as _TaskAlias
    from task_store import STATUS_PENDING as _STATUS_PENDING_ALIAS
    from task_store import STATUS_DONE as _STATUS_DONE_ALIAS
    from task_store import DEFAULT_STORE_PATH as _DEFAULT_STORE_PATH_ALIAS
    from task_store import validate_title as _validate_title_alias
    from task_store import validate_task_id as _validate_task_id_alias
    from task_store import normalize_status as _normalize_status_alias
    from task_store import format_task_line as _format_task_line_alias
    from task_store import load_tasks as _load_tasks_alias
    from task_store import save_tasks as _save_tasks_alias
    from task_store import add_task as _add_task_alias
    from task_store import list_tasks as _list_tasks_alias
    from task_store import complete_task as _complete_task_alias
except ImportError:  # pragma: no cover
    from .task_store import TaskStore, TaskStoreError, Task
    from .task_store import STATUS_PENDING, STATUS_DONE, DEFAULT_STORE_PATH
    from .task_store import format_task_line
    from .task_store import validate_title, validate_task_id
    from .task_store import normalize_status
    from .task_store import load_tasks, save_tasks
    from .task_store import add_task, list_tasks, complete_task
    from .task_store import ValidationError, MalformedStoreError
    from .task_store import TaskNotFoundError, DuplicateTaskError
    from .task_store import InvalidTaskIdError, InvalidTitleError
    from .task_store import InvalidStatusError, CorruptStoreError
    from .task_store import StorageError


PROG_NAME = "task-cli"


def build_parser() -> argparse.ArgumentParser:
    """Build the argument parser for the task CLI."""
    parser = argparse.ArgumentParser(
        prog=PROG_NAME,
        description="Manage a simple JSON-backed task list.",
    )
    parser.add_argument(
        "--store",
        "-s",
        default=str(DEFAULT_STORE_PATH),
        help="Path to the JSON task store (default: %(default)s).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit machine-readable JSON output.",
    )

    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND")

    add_parser = subparsers.add_parser("add", help="Add a new task.")
    add_parser.add_argument("title", help="Title of the task to add.")
    add_parser.add_argument(
        "--id",
        dest="task_id",
        default=None,
        help="Optional explicit task identifier.",
    )
    add_parser.set_defaults(func=cmd_add)

    list_parser = subparsers.add_parser("list", help="List tasks.")
    list_parser.add_argument(
        "--status",
        choices=[STATUS_PENDING, STATUS_DONE, "all"],
        default="all",
        help="Filter tasks by status (default: all).",
    )
    list_parser.set_defaults(func=cmd_list)

    complete_parser = subparsers.add_parser("complete", help="Mark a task complete.")
    complete_parser.add_argument("task_id", help="Identifier of the task to complete.")
    complete_parser.set_defaults(func=cmd_complete)

    return parser


def _open_store(path: str) -> TaskStore:
    """Create a TaskStore for the given path."""
    return TaskStore(path)


def _emit_json(payload: object) -> None:
    print(json.dumps(payload, indent=2, sort_keys=True))


def _task_to_dict(task: Any) -> Dict[str, Any]:
    if hasattr(task, "to_dict"):
        return task.to_dict()
    return {
        "id": getattr(task, "id", None),
        "title": getattr(task, "title", None),
        "status": getattr(task, "status", None),
    }


def _add(store: TaskStore, title: str, task_id: Optional[str]) -> Any:
    """Add a task, tolerating either keyword or positional task_id APIs."""
    try:
        return store.add_task(title, task_id=task_id)
    except TypeError:
        return store.add_task(title, task_id)


def _list(store: TaskStore, status: Optional[str]) -> List[Any]:
    """List tasks, tolerating either keyword or positional status APIs."""
    try:
        return store.list_tasks(status=status)
    except TypeError:
        return store.list_tasks(status)


def _complete(store: TaskStore, task_id: str) -> Any:
    return store.complete_task(task_id)


def cmd_add(args: argparse.Namespace) -> int:
    store = _open_store(args.store)
    task = _add(store, args.title, args.task_id)
    if args.as_json:
        _emit_json({"added": _task_to_dict(task)})
    else:
        print(f"Added task {task.id}: {task.title}")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    store = _open_store(args.store)
    status = None if args.status == "all" else args.status
    tasks = _list(store, status)
    if args.as_json:
        _emit_json({"tasks": [_task_to_dict(t) for t in tasks]})
    else:
        if not tasks:
            print("No tasks found.")
        else:
            for task in tasks:
                print(format_task_line(task))
    return 0


def cmd_complete(args: argparse.Namespace) -> int:
    store = _open_store(args.store)
    task = _complete(store, args.task_id)
    if args.as_json:
        _emit_json({"completed": _task_to_dict(task)})
    else:
        print(f"Completed task {task.id}: {task.title}")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    """Entry point for the task CLI."""
    parser = build_parser()
    args = parser.parse_args(argv)

    if not getattr(args, "command", None):
        parser.print_help()
        return 2

    try:
        return int(args.func(args))
    except (ValidationError, TaskStoreError, StorageError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

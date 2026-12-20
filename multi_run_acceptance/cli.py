#!/usr/bin/env python3
"""Command-line interface for the task-list store.

Wires argparse subcommands to the operations exposed by task_store.py.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional

# Allow running this file directly (python3 multi_run_acceptance/cli.py ...)
# as well as importing it as part of a package.
_THIS_DIR = Path(__file__).resolve().parent
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))

try:  # pragma: no cover - import shim
    from task_store import (  # type: ignore
        DEFAULT_STORE_PATH,
        TaskStoreError,
        add_task,
        complete_task,
        list_tasks,
        load_tasks,
    )
    _IMPORT_ERROR: Optional[Exception] = None
except Exception as exc:  # pragma: no cover - defensive
    DEFAULT_STORE_PATH = "tasks.json"  # type: ignore
    TaskStoreError = Exception  # type: ignore
    add_task = list_tasks = complete_task = load_tasks = None  # type: ignore
    _IMPORT_ERROR = exc


def _store_path(args: argparse.Namespace) -> str:
    return getattr(args, "store", None) or DEFAULT_STORE_PATH


def _print_tasks(tasks: List[dict]) -> None:
    if not tasks:
        print("No tasks found.")
        return
    for task in tasks:
        status = "[x]" if task.get("done") else "[ ]"
        print(f"{status} {task.get('id')}: {task.get('title')}")


def cmd_add(args: argparse.Namespace) -> int:
    try:
        task = add_task(args.title, _store_path(args))
    except TaskStoreError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"Added task {task['id']}: {task['title']}")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    try:
        tasks = list_tasks(_store_path(args), include_completed=not args.pending)
    except TaskStoreError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(tasks, indent=2))
    else:
        _print_tasks(tasks)
    return 0


def cmd_complete(args: argparse.Namespace) -> int:
    try:
        task = complete_task(args.task_id, _store_path(args))
    except TaskStoreError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"Completed task {task['id']}: {task['title']}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="task-cli",
        description="A tiny JSON-backed task list CLI.",
    )
    parser.add_argument(
        "--store",
        default=DEFAULT_STORE_PATH,
        help=f"Path to the JSON store file (default: {DEFAULT_STORE_PATH}).",
    )

    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    p_add = sub.add_parser("add", help="Add a new task.")
    p_add.add_argument("title", help="Title of the task to add.")
    p_add.set_defaults(func=cmd_add)

    p_list = sub.add_parser("list", help="List tasks.")
    p_list.add_argument(
        "--pending",
        action="store_true",
        help="Only show tasks that are not yet completed.",
    )
    p_list.add_argument(
        "--json",
        action="store_true",
        help="Emit the task list as JSON.",
    )
    p_list.set_defaults(func=cmd_list)

    p_done = sub.add_parser("complete", help="Mark a task as completed.")
    p_done.add_argument("task_id", type=int, help="ID of the task to complete.")
    p_done.set_defaults(func=cmd_complete)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    if _IMPORT_ERROR is not None:
        print(f"error: could not import task_store: {_IMPORT_ERROR}", file=sys.stderr)
        return 2

    parser = build_parser()
    args = parser.parse_args(argv)

    if not getattr(args, "command", None):
        parser.print_help()
        return 0

    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())

# Task-List CLI (multi_run_acceptance)

A small, self-contained Python task-list command-line application. It stores tasks in a JSON file, validates input, and supports adding, listing, and completing tasks. No third-party dependencies are required.

## Contents

| File | Purpose |
| --- | --- |
| `task_store.py` | JSON persistence layer, input validation, and the `add` / `list` / `complete` operations. |
| `cli.py` | Command-line interface that parses arguments and calls into `task_store.py`. |
| `test_task_store.py` | Unit tests for the storage layer (add, list, complete, invalid input, malformed JSON, persistence). |
| `test_cli.py` | Tests for the command-line interface and its exit codes / output. |
| `README.md` | Setup and usage documentation (this file). |

## Requirements

- Python 3.8 or newer (standard library only).
- No installation step is required; run the files directly from the repository root.

## Setup

From the repository root:

```bash
cd multi_run_acceptance
```

By default the CLI reads and writes a JSON file named `tasks.json` in the current working directory. You can point it at a different file with the `--store` (or `-s`) option.

## Usage

All commands are run from the repository root and use the module path `multi_run_acceptance/cli.py`.

### Add a task

```bash
python3 multi_run_acceptance/cli.py --store tasks.json add "Write the README"
```

Adds a task with an auto-generated id and prints a confirmation. Empty or whitespace-only titles are rejected with a non-zero exit code.

### List tasks

```bash
python3 multi_run_acceptance/cli.py --store tasks.json list
```

Prints every task with its id, status (open or done), and title. With no tasks the command reports an empty list.

### Complete a task

```bash
python3 multi_run_acceptance/cli.py --store tasks.json complete 1
```

Marks the task with the given id as completed. Unknown ids or non-integer ids are rejected with a non-zero exit code.

### Example session

```bash
$ python3 multi_run_acceptance/cli.py --store /tmp/tasks.json add "Buy milk"
Added task 1: Buy milk

$ python3 multi_run_acceptance/cli.py --store /tmp/tasks.json add "Walk the dog"
Added task 2: Walk the dog

$ python3 multi_run_acceptance/cli.py --store /tmp/tasks.json list
1 [open] Buy milk
2 [open] Walk the dog

$ python3 multi_run_acceptance/cli.py --store /tmp/tasks.json complete 1
Completed task 1: Buy milk

$ python3 multi_run_acceptance/cli.py --store /tmp/tasks.json list
1 [done] Buy milk
2 [open] Walk the dog
```

## Data format

Tasks are stored as a JSON array in the store file:

```json
[
  {"id": 1, "title": "Buy milk", "done": true},
  {"id": 2, "title": "Walk the dog", "done": false}
]
```

The store is created automatically when missing. If the file exists but contains malformed JSON, the CLI reports a clear error and exits with a non-zero status instead of crashing.

## Running the tests

Run the full test suite from the repository root:

```bash
python3 -m unittest discover -s multi_run_acceptance -p 'test_*.py'
```

Run an individual test module:

```bash
python3 -m unittest multi_run_acceptance.test_task_store -v
python3 -m unittest multi_run_acceptance.test_cli -v
```

The tests cover:

- Adding tasks and assigning incrementing ids.
- Listing tasks, including an empty store.
- Completing existing tasks and rejecting unknown ids.
- Invalid input (empty titles, non-integer ids, missing fields).
- Malformed JSON in the store file.
- Persistence across separate loads of the JSON file.

## Verification

Compile every Python file and run the complete test suite:

```bash
python3 -m py_compile \
  multi_run_acceptance/task_store.py \
  multi_run_acceptance/cli.py \
  multi_run_acceptance/test_task_store.py \
  multi_run_acceptance/test_cli.py

python3 -m unittest discover -s multi_run_acceptance -p 'test_*.py'
```

Both commands must exit with status 0 before the work is considered complete.

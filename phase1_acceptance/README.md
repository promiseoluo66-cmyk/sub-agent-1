# Task Tracker CLI

A small, dependency-free command-line task manager. Tasks are stored in a JSON file.

## Requirements

- Python 3.9 or newer
- No third-party packages

## Usage

Run commands from the repository root:

```bash
python phase1_acceptance/task_tracker.py --file phase1_acceptance/sample_tasks.json list
python phase1_acceptance/task_tracker.py --file phase1_acceptance/sample_tasks.json add "Write documentation"
python phase1_acceptance/task_tracker.py --file phase1_acceptance/sample_tasks.json complete 1
```

The `--file` option may point to any writable JSON task file. If the file does not exist, the tracker starts with an empty task list.

## JSON format

The file must contain a JSON array. Each task is an object with:
- `id`: unique positive integer
- `title`: non-empty string
- `completed`: boolean

Example:

```json
[
  {"id": 1, "title": "Review project requirements", "completed": false},
  {"id": 2, "title": "Run Task Tracker tests", "completed": true}
]
```

Additional task properties are preserved when tasks are loaded and saved. New IDs are assigned as one greater than the current maximum ID.

## Validation and errors

Malformed JSON, non-array documents, missing fields, duplicate or invalid IDs, empty titles, and invalid completion values are rejected with a useful error. Completing an unknown task also returns an error. The file is written atomically to reduce the risk of data loss if a write is interrupted.

The CLI exits with status 0 on success, 1 on task-file or validation errors, and 2 for command-line usage errors.

## Tests

From the repository root, run:

```bash
python -m py_compile phase1_acceptance/task_tracker.py
python -m unittest discover -s phase1_acceptance -v
```

The tests cover missing files, adding and completing tasks while preserving existing records, malformed JSON, missing fields, invalid IDs, unknown tasks, and CLI list/add/complete operations.

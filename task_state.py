"""Versioned, partitioned task state with legacy state.json migration."""

import hashlib
import json
import os
import re
from pathlib import Path

from worker_safety import atomic_write_json

SCHEMA_VERSION = 1

def _migrate_v0_to_v1(document):
    """Upgrade an unversioned document without changing its data shape."""
    migrated = dict(document)
    migrated["schema_version"] = 1
    return migrated


# Each key is the source schema version; each function returns the next version.
SCHEMA_MIGRATIONS = {
    0: _migrate_v0_to_v1,
}


TASK_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
MUTABLE_STEP_FIELDS = {"attempts", "done", "last_error", "started_at", "completed_at", "result", "status", "last_output", "verification", "attempt_started_at", "attempt_completed_at", "duration_seconds"}


def _task_directory(task_id, root):
    """Resolve a task directory without allowing task IDs to escape the state root."""
    if not isinstance(task_id, str) or not TASK_ID_PATTERN.fullmatch(task_id) or task_id in {".", ".."}:
        raise ValueError("task_id must contain only safe filename characters")
    base = (Path(root) / "state").resolve()
    destination = (base / task_id).resolve()
    if destination.parent != base:
        raise ValueError("task_id resolves outside the state directory")
    return destination


def migrate_document(value, path="<memory>"):
    """Apply registered schema migrations and reject unknown/future versions."""
    if not isinstance(value, dict):
        raise ValueError(f"state document must be an object: {path}")
    version = value.get("schema_version", 0)
    if type(version) is not int or version < 0:
        raise ValueError(f"invalid state schema version {version!r} in {path}")
    if version > SCHEMA_VERSION:
        raise ValueError(f"unsupported future state schema version {version!r} in {path}")

    migrated = dict(value)
    while version < SCHEMA_VERSION:
        migration = SCHEMA_MIGRATIONS.get(version)
        if migration is None:
            raise ValueError(f"no migration registered from schema version {version} in {path}")
        migrated = migration(migrated)
        next_version = migrated.get("schema_version")
        if type(next_version) is not int or next_version != version + 1:
            raise ValueError(f"invalid migration result for schema version {version} in {path}")
        version = next_version
    return migrated


def _read_json(path):
    """Read a state document, migrate older schemas, and persist upgrades atomically."""
    path = Path(path)
    with path.open("r", encoding="utf-8") as stream:
        value = json.load(stream)
    migrated = migrate_document(value, path)
    if migrated != value:
        atomic_write_json(path, migrated)
    return migrated


def _append_history(path, events):
    """Append only unseen history events and fsync the append before returning."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = set()
    if path.exists():
        with path.open("r", encoding="utf-8") as stream:
            for line in stream:
                if line.strip():
                    event = json.loads(line)
                    if isinstance(event, dict) and event.get("event_id"):
                        existing.add(event["event_id"])
    with path.open("a", encoding="utf-8") as stream:
        for event in events:
            if not isinstance(event, dict):
                continue
            canonical = json.dumps(event, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
            event_id = event.get("event_id") or hashlib.sha256(canonical.encode("utf-8")).hexdigest()
            if event_id in existing:
                continue
            record = dict(event)
            record["event_id"] = event_id
            stream.write(json.dumps(record, sort_keys=True, ensure_ascii=False) + "\n")
            existing.add(event_id)
        stream.flush()
        os.fsync(stream.fileno())


def save_partitioned_state(snapshot, root="."):
    """Persist task metadata, plan, step execution, verification, and history separately."""
    if not isinstance(snapshot, dict) or not snapshot.get("task_id"):
        raise ValueError("task state must include task_id")
    task_id = snapshot["task_id"]
    directory = _task_directory(task_id, root)
    directory.mkdir(parents=True, exist_ok=True)
    steps = snapshot.get("steps", [])
    if not isinstance(steps, list):
        raise ValueError("task steps must be a list")

    meta = {
        key: value for key, value in snapshot.items()
        if key not in {"steps", "history", "verification"}
    }
    meta.update({"schema_version": SCHEMA_VERSION, "task_id": task_id})
    plan_steps = []
    for step in steps:
        if not isinstance(step, dict):
            raise ValueError("each task step must be an object")
        plan_steps.append({key: value for key, value in step.items() if key not in MUTABLE_STEP_FIELDS})
    plan = {"schema_version": SCHEMA_VERSION, "task_id": task_id, "steps": plan_steps}
    runtime_steps = [
        {key: value for key, value in step.items()
         if key == "id" or key in MUTABLE_STEP_FIELDS}
        for step in steps
    ]
    execution = {"schema_version": SCHEMA_VERSION, "task_id": task_id, "steps": runtime_steps}
    verification = {
        "schema_version": SCHEMA_VERSION,
        "task_id": task_id,
        "results": snapshot.get("verification", {}),
    }

    atomic_write_json(directory / "meta.json", meta)
    atomic_write_json(directory / "plan.json", plan)
    atomic_write_json(directory / "steps.json", execution)
    atomic_write_json(directory / "verification.json", verification)
    _append_history(directory / "history.jsonl", snapshot.get("history", []))
    atomic_write_json(Path(root) / "state" / "current.json", {
        "schema_version": SCHEMA_VERSION,
        "task_id": task_id,
    })
    return directory


def load_partitioned_state(task_id, root="."):
    """Reconstruct the worker's legacy in-memory state from partitioned documents."""
    directory = _task_directory(task_id, root)
    if not directory.exists():
        return None
    meta = _read_json(directory / "meta.json")
    plan = _read_json(directory / "plan.json")
    execution = _read_json(directory / "steps.json")
    verification = _read_json(directory / "verification.json")
    if any(item.get("task_id") != task_id for item in (meta, plan, execution, verification)):
        raise ValueError("partitioned task state contains mismatched task IDs")

    plan_by_id = {str(step.get("id")): step for step in plan.get("steps", [])}
    merged_steps = []
    for runtime_step in execution.get("steps", []):
        if not isinstance(runtime_step, dict):
            raise ValueError("persisted execution step must be an object")
        base = dict(plan_by_id.get(str(runtime_step.get("id")), {}))
        base.update(runtime_step)
        merged_steps.append(base)

    snapshot = {key: value for key, value in meta.items() if key not in {"schema_version", "task_id"}}
    snapshot["task_id"] = task_id
    snapshot["steps"] = merged_steps
    snapshot["verification"] = verification.get("results", {})
    history_path = directory / "history.jsonl"
    history = []
    if history_path.exists():
        with history_path.open("r", encoding="utf-8") as stream:
            for line in stream:
                if line.strip():
                    history.append(json.loads(line))
    snapshot["history"] = history[-30:]
    return snapshot


def load_task_state(task_id, root=".", legacy_path="state.json"):
    """Load one explicitly selected task without consulting the global active pointer.

    The active pointer is a convenience for single-task workflow events. Recovery
    events must address their task partition directly so an unrelated task cannot
    shadow a blocked checkpoint.
    """
    directory = _task_directory(task_id, root)
    if directory.exists():
        return load_partitioned_state(task_id, root)

    legacy = Path(root) / legacy_path
    if not legacy.exists():
        return None
    with legacy.open("r", encoding="utf-8") as stream:
        snapshot = json.load(stream)
    if not isinstance(snapshot, dict) or snapshot.get("task_id") != task_id:
        return None
    save_partitioned_state(snapshot, root)
    return snapshot


def load_current_state(root=".", legacy_path="state.json"):
    """Load the active partitioned task, migrating a legacy state.json when necessary."""
    pointer = Path(root) / "state" / "current.json"
    if pointer.exists():
        current = _read_json(pointer)
        state = load_partitioned_state(current.get("task_id"), root)
        if state is None:
            raise ValueError("active task pointer references missing partitioned state")
        return state
    legacy = Path(root) / legacy_path
    if not legacy.exists():
        return None
    with legacy.open("r", encoding="utf-8") as stream:
        snapshot = json.load(stream)
    if not isinstance(snapshot, dict) or not snapshot.get("task_id"):
        raise ValueError("legacy state.json must contain a task_id")
    save_partitioned_state(snapshot, root)
    return snapshot

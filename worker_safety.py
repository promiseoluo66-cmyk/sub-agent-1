"""Small, deterministic safety primitives for the worker runtime."""

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path, PurePosixPath


def validate_relative_target(value, root=None):
    """Validate a deliverable path and ensure its resolved destination stays in root."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("target_file must be a non-empty relative path")
    raw = value.strip()
    if "\\" in raw or raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        raise ValueError(f"unsafe target_file path: {raw!r}")
    if any(part in ("", ".", "..") for part in raw.split("/")):
        raise ValueError(f"unsafe target_file path: {raw!r}")
    pure = PurePosixPath(raw)
    base = Path(root or Path.cwd()).resolve()
    destination = (base / pure.as_posix()).resolve()
    if destination != base and base not in destination.parents:
        raise ValueError(f"target_file escapes repository: {raw}")
    return pure.as_posix()


def atomic_write_json(path, value):
    """Durably replace a JSON file without exposing partial writes."""
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=".tmp", dir=str(destination.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, destination)
        try:
            directory_fd = os.open(str(destination.parent), os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        except OSError:
            # Some filesystems do not support fsync on directory descriptors.
            pass
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def stable_report_id(payload):
    """Return a stable identity for the same logical task result.

    The commit SHA is deliberately excluded because workflow cleanup can create a
    later commit while the logical report remains unchanged.
    """
    identity = {
        key: payload.get(key)
        for key in ("task_id", "status", "steps_done", "steps_total", "summary", "errors")
    }
    canonical = json.dumps(identity, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def atomic_write_text(path, content, root=None):
    """Atomically write UTF-8 deliverables after repository-boundary validation."""
    if not isinstance(content, str):
        raise TypeError("deliverable content must be text")
    base = Path(root or Path.cwd()).resolve()
    relative = validate_relative_target(str(path), base)
    destination = (base / relative).resolve()
    if destination == base or base not in destination.parents:
        raise ValueError(f"deliverable path escapes repository: {relative}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Re-resolve after directory creation to reject a symlink introduced in the path.
    destination = (base / relative).resolve()
    if destination == base or base not in destination.parents:
        raise ValueError(f"deliverable path escapes repository: {relative}")
    fd, temporary = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=".tmp", dir=str(destination.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, destination)
        try:
            directory_fd = os.open(str(destination.parent), os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        except OSError:
            pass
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return relative

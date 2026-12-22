"""Task-wide execution-time accounting across bounded worker invocations."""

import math


def _non_negative_number(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a non-negative finite number")
    parsed = float(value)
    if not math.isfinite(parsed) or parsed < 0:
        raise ValueError(f"{name} must be a non-negative finite number")
    return parsed


def account_active_runtime(state, elapsed_seconds):
    """Add one worker-process interval to the persisted task-wide runtime."""
    if not isinstance(state, dict):
        raise ValueError("state must be an object")
    elapsed = _non_negative_number(elapsed_seconds, "elapsed_seconds")
    accumulated = _non_negative_number(
        state.get("active_runtime_seconds", 0), "active_runtime_seconds"
    )
    state["active_runtime_seconds"] = round(accumulated + elapsed, 3)
    return state["active_runtime_seconds"]


def task_runtime_exceeded(state, uncheckpointed_seconds=0):
    """Check active execution time, excluding downtime between worker runs.

    Legacy checkpoints without active_runtime_seconds start at zero because
    their prior idle-inclusive wall-clock age cannot safely be treated as CPU
    or worker execution time.
    """
    if not isinstance(state, dict):
        raise ValueError("state must be an object")
    max_hours = _non_negative_number(state.get("max_total_hours", 12), "max_total_hours")
    accumulated = _non_negative_number(
        state.get("active_runtime_seconds", 0), "active_runtime_seconds"
    )
    pending = _non_negative_number(uncheckpointed_seconds, "uncheckpointed_seconds")
    return accumulated + pending > max_hours * 3600

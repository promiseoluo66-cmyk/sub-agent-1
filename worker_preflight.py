"""Deterministic, bounded configuration checks for worker pre-run readiness."""

MAX_PLAN_STEPS = 25
DEFAULT_MAX_RUN_SECONDS = 18_000
MIN_MAX_RUN_SECONDS = 60
MAX_MAX_RUN_SECONDS = 19_800
DEFAULT_MAX_STEPS_PER_RUN = 2
MAX_STEPS_PER_RUN = 5


def validate_plan_size(steps):
    """Reject malformed or oversized plans before any step can execute."""
    if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_PLAN_STEPS:
        raise ValueError(
            f"Planner must return between 1 and {MAX_PLAN_STEPS} steps"
        )
    return steps


def parse_max_run_seconds(value=None):
    """Parse the worker wall-clock budget within the Actions job's safe ceiling."""
    raw = str(DEFAULT_MAX_RUN_SECONDS if value is None else value)
    try:
        parsed = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("MAX_RUN_SECONDS must be an integer") from exc
    if not MIN_MAX_RUN_SECONDS <= parsed <= MAX_MAX_RUN_SECONDS:
        raise ValueError(
            f"MAX_RUN_SECONDS must be between {MIN_MAX_RUN_SECONDS} "
            f"and {MAX_MAX_RUN_SECONDS}"
        )
    return parsed


def resolve_max_steps_per_run(task_id, authorized_test_task_id, override_value=None):
    """Apply the five-step override only to one explicitly allowlisted task."""
    if not task_id or not authorized_test_task_id or task_id != authorized_test_task_id:
        return DEFAULT_MAX_STEPS_PER_RUN
    return parse_max_steps_per_run(override_value)


def parse_max_steps_per_run(value=None):
    """Parse a bounded per-run step count."""
    raw = str(DEFAULT_MAX_STEPS_PER_RUN if value is None else value)
    try:
        parsed = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("MAX_STEPS_PER_RUN must be an integer") from exc
    if not 1 <= parsed <= MAX_STEPS_PER_RUN:
        raise ValueError(
            f"MAX_STEPS_PER_RUN must be between 1 and {MAX_STEPS_PER_RUN}"
        )
    return parsed

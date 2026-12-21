"""Safe reconciliation of persisted blocked worker tasks before resuming them."""

from pathlib import Path

from worker_safety import validate_relative_target
from dependency_recovery import dependency_graph, invalidate_downstream
from b2_workspace import is_reserved_workspace_path


def reconcile_blocked_state(state, verify_command, file_exists=None, root="."):
    """Re-verify existing deliverables and make only verified steps resumable.

    verify_command receives a persisted shell verification command and returns
    (return_code, output). Missing or failing deliverables remain pending and
    have their retry counter reset so the normal worker loop can repair them.
    """
    if not isinstance(state, dict) or state.get("status") != "blocked":
        raise ValueError("only a blocked task can be reconciled")
    steps = state.get("steps")
    if not isinstance(steps, list):
        raise ValueError("blocked task steps must be a list")
    if not steps:
        # A Planner can fail before producing the first plan. Such a checkpoint
        # has nothing to re-verify; make the same task resumable so the Planner
        # can run again without resetting its budget or identity.
        state["status"] = "in_progress"
        state["blocked_reason"] = None
        state.setdefault("history", []).append({
            "event": "blocked_task_reconciled",
            "verified_steps": [],
            "reason": "no_plan_to_reconcile",
        })
        return []

    dependency_graph(steps)  # Reject malformed graphs before changing persisted task state.
    exists = file_exists or (lambda value: Path(value).is_file())
    verified = []
    failed_roots = []
    for step in steps:
        if not isinstance(step, dict):
            raise ValueError("persisted task contains an invalid step")
        target = step.get("target_file")
        if not isinstance(target, str) or not target.strip():
            raise ValueError("persisted step is missing target_file")
        try:
            normalized_target = validate_relative_target(target, root)
            if is_reserved_workspace_path(normalized_target):
                raise ValueError("persisted step targets a reserved or sensitive project file")
        except ValueError as exc:
            raise ValueError("persisted step contains an unsafe target_file") from exc
        command = step.get("verify")
        if not isinstance(command, str) or not command.strip():
            raise ValueError("persisted step is missing its verification command")

        # A persisted running state is an interrupted attempt, never proof of completion.
        if step.get("status") == "running":
            step["status"] = "pending"
            step["last_error"] = "previous worker run ended before the step checkpoint"
        if not exists(target):
            step["done"] = False
            step["attempts"] = 0
            step["last_error"] = "deliverable missing during blocked-task recovery"
            step["status"] = "pending"
            for field in ("completed_at", "result", "last_output", "verification"):
                step.pop(field, None)
            failed_roots.append(step.get("id"))
            continue

        try:
            return_code, output = verify_command(command)
        except Exception as exc:
            return_code, output = 1, str(exc)
        if return_code == 0:
            step["done"] = True
            step["status"] = "completed"
            step["completed_at"] = step.get("completed_at") or __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat().replace("+00:00", "Z")
            step["last_error"] = None
            verified.append(step.get("id"))
        else:
            step["done"] = False
            step["attempts"] = 0
            step["last_error"] = str(output)[-1500:]
            step["status"] = "pending"
            for field in ("completed_at", "result", "last_output", "verification"):
                step.pop(field, None)
            failed_roots.append(step.get("id"))

    if failed_roots:
        invalidate_downstream(
            state, failed_roots, "upstream deliverable failed blocked-task recovery"
        )

    state["status"] = "in_progress"
    state["blocked_reason"] = None
    state.setdefault("history", []).append({
        "event": "blocked_task_reconciled",
        "verified_steps": verified,
    })
    return verified

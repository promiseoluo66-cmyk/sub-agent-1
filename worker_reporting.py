"""Build the terminal report payload consumed by Main-Boss."""

from worker_safety import stable_report_id


def build_report_payload(state, agent_id, source_repo, head_sha):
    """Create a deterministic, Main-Boss-compatible terminal report."""
    if not isinstance(state, dict):
        raise ValueError("worker state must be an object")
    status = state.get("status")
    if status not in {"completed", "blocked"}:
        raise ValueError("only terminal worker states can be reported")
    steps = state.get("steps")
    if not isinstance(steps, list):
        raise ValueError("worker steps must be a list")

    payload = {
        "agent_id": str(agent_id),
        "task_id": state["task_id"],
        "source_repo": str(source_repo),
        "status": status,
        "steps_done": sum(1 for step in steps if step.get("done")),
        "steps_total": len(steps),
        "summary": state.get("blocked_reason") or (
            "all done" if status == "completed" else "finished"
        ),
        "errors": [state["blocked_reason"]] if state.get("blocked_reason") else [],
        "head_sha": str(head_sha),
        "report_url": f"https://github.com/{source_repo}",
    }
    payload["report_id"] = stable_report_id(payload)
    return payload

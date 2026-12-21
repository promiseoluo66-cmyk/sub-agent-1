"""Build the terminal report payload consumed by Main-Boss."""
import os
from worker_safety import stable_report_id
from observability import build_step_metrics, redact


def build_report_payload(state, agent_id, source_repo, head_sha):
    """Create a deterministic, backwards-compatible terminal report."""
    if not isinstance(state, dict):
        raise ValueError("worker state must be an object")
    status = state.get("status")
    if status not in {"completed", "blocked"}:
        raise ValueError("only terminal worker states can be reported")
    steps = state.get("steps")
    if not isinstance(steps, list):
        raise ValueError("worker steps must be a list")

    metrics = build_step_metrics(steps)
    errors = []
    if state.get("blocked_reason"):
        errors.append(str(state["blocked_reason"])[:1000])
    for step in steps:
        if step.get("last_error"):
            errors.append(f"step {step.get('id')}: {str(step['last_error'])[:500]}")
    errors = list(dict.fromkeys(errors))[:10]
    run_id = os.environ.get("GITHUB_RUN_ID")
    run_url = (
        f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/"
        f"{os.environ.get('GITHUB_REPOSITORY', source_repo)}/actions/runs/{run_id}"
        if run_id else None
    )
    artifact_name = (
        f"agent-observability-{run_id}-{os.environ.get('GITHUB_RUN_ATTEMPT', '1')}"
        if run_id else None
    )
    payload = {
        "agent_id": str(agent_id),
        "task_id": state["task_id"],
        "project_id": state.get("project_id"),
        "source_repo": str(source_repo),
        "status": status,
        "steps_done": metrics["steps_done"],
        "steps_total": metrics["steps_total"],
        "summary": state.get("blocked_reason") or ("all done" if status == "completed" else "finished"),
        "errors": errors,
        "head_sha": str(head_sha),
        "report_url": f"https://github.com/{source_repo}",
        "run_url": run_url,
        "artifact_name": artifact_name,
        "metrics": {
            "steps_failed": metrics["steps_failed"],
            "total_duration_seconds": round(sum(
                float(item.get("duration_seconds") or 0) for item in metrics["steps"]
            ), 3),
            "llm_calls_used": int(state.get("llm_calls_used", 0) or 0),
            "token_usage": state.get("token_usage", {}),
            "plan_version": int(state.get("plan_version", 1) or 1),
            "replan_count": int(state.get("replan_count", 0) or 0),
            "relay_count": int(state.get("relay_count", 0) or 0),
            "coherence_status": (state.get("coherence_report") or {}).get("passed"),
            "verification_status": (state.get("verification_report") or {}).get("status"),
        },
    }
    if state.get("workspace_backend") in {"cloudflare_r2", "unavailable"}:
        payload["workspace_backend"] = state["workspace_backend"]
    payload = redact(payload)
    payload["report_id"] = stable_report_id(payload)
    return payload

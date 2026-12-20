"""Structured, redacted execution telemetry and downloadable task diagnostics."""
import datetime
import json
import os
import re
import tempfile
from pathlib import Path

TASK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
SENSITIVE_KEY = re.compile(r"(?:.*[_-])?(?:api[_-]?key|authorization|access[_-]?token|refresh[_-]?token|token|secret|password|credential|(?:github|gh)[_-]?pat)", re.I)
SECRET_VALUE = re.compile(r"(?i)(bearer\s+|(?:api[_-]?key|access[_-]?token|password|secret)\s*[:=]\s*)[^\s,;]+")


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")


def redact(value):
    if isinstance(value, dict):
        return {str(k): ("[REDACTED]" if SENSITIVE_KEY.fullmatch(str(k)) else redact(v))
                for k, v in value.items()}
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, str):
        return SECRET_VALUE.sub(r"\1[REDACTED]", value)[:4000]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return str(value)[:1000]


def artifact_root(task_id):
    if not isinstance(task_id, str) or not TASK_ID_RE.fullmatch(task_id):
        raise ValueError("unsafe task_id for observability artifacts")
    configured = os.environ.get("OBSERVABILITY_DIR")
    if configured:
        base = Path(configured).resolve()
    else:
        base = (Path(os.environ.get("RUNNER_TEMP", tempfile.gettempdir())) / "agent-observability").resolve()
    destination = (base / task_id).resolve()
    if destination.parent != base:
        raise ValueError("observability artifact path escaped its root")
    destination.mkdir(parents=True, exist_ok=True)
    return destination


def _append_jsonl(path, document):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(redact(document), sort_keys=True, ensure_ascii=False) + "\\n")
        stream.flush()
        os.fsync(stream.fileno())


def emit_event(event, task_id=None, **fields):
    """Write one structured event to the artifact stream and Actions log."""
    task_id = task_id or os.environ.get("TASK_ID", "unknown")
    record = {
        "timestamp": utc_now(),
        "event": str(event),
        "task_id": task_id,
        "run_id": os.environ.get("GITHUB_RUN_ID"),
        "run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT"),
        **fields,
    }
    safe = redact(record)
    try:
        root = artifact_root(task_id)
        _append_jsonl(root / "events.jsonl", safe)
    except Exception as exc:
        # Telemetry must never prevent the worker from checkpointing or reporting.
        safe["telemetry_write_error"] = type(exc).__name__
    print(json.dumps(safe, sort_keys=True, ensure_ascii=False), flush=True)
    return safe


def build_step_metrics(steps):
    metrics = []
    for step in steps if isinstance(steps, list) else []:
        if not isinstance(step, dict):
            continue
        metrics.append({
            "step_id": str(step.get("id", "")),
            "title": str(step.get("title", ""))[:200],
            "target_file": str(step.get("target_file", ""))[:500],
            "status": step.get("status") or ("completed" if step.get("done") else "failed" if step.get("last_error") else "pending"),
            "attempts": int(step.get("attempts", 0) or 0),
            "started_at": step.get("started_at"),
            "completed_at": step.get("completed_at"),
            "duration_seconds": step.get("duration_seconds"),
            "verification": redact(step.get("verification", {})),
            "last_error": redact(str(step.get("last_error") or "")[:1500]) if step.get("last_error") else None,
        })
    return {
        "steps_total": len(metrics),
        "steps_done": sum(1 for item in metrics if item["status"] == "completed" or item["status"] == "done"),
        "steps_failed": sum(1 for item in metrics if item["status"] in {"failed", "blocked"}),
        "steps": metrics,
    }


def _write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(redact(value), stream, ensure_ascii=False, sort_keys=True, indent=2)
        stream.write("\\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def write_task_artifacts(state, report_payload, repo_root="."):
    """Create a portable diagnostic bundle outside the checked-out repository."""
    task_id = state.get("task_id")
    root = artifact_root(task_id)
    metrics = build_step_metrics(state.get("steps", []))
    _write_json(root / "report.json", report_payload)
    _write_json(root / "execution.json", {
        "task_id": task_id,
        "status": state.get("status"),
        "started_at": state.get("started_at"),
        "last_updated": state.get("last_updated"),
        "blocked_reason": state.get("blocked_reason"),
        "plan_version": state.get("plan_version"),
        "replan_count": state.get("replan_count"),
        "relay_count": state.get("relay_count"),
        "llm_calls_used": state.get("llm_calls_used"),
        "token_usage": state.get("token_usage"),
        "usage_unavailable": state.get("usage_unavailable"),
        "metrics": metrics,
    })
    if state.get("coherence_report") is not None:
        _write_json(root / "coherence-report.json", state["coherence_report"])
    if state.get("verification_report") is not None:
        _write_json(root / "verification-report.json", state["verification_report"])

    history_path = Path(repo_root) / "state" / str(task_id) / "history.jsonl"
    history_output = root / "task-history.jsonl"
    history_items = []
    if history_path.is_file():
        with history_path.open("r", encoding="utf-8") as stream:
            for line in stream:
                if line.strip():
                    try:
                        history_items.append(redact(json.loads(line)))
                    except json.JSONDecodeError:
                        history_items.append({"event": "history_parse_error", "raw_excerpt": line[:500]})
    else:
        history_items = [redact(item) for item in state.get("history", [])]
    history_output.write_text(
        "".join(json.dumps(item, sort_keys=True, ensure_ascii=False) + "\\n" for item in history_items),
        encoding="utf-8",
    )
    emit_event("artifact_bundle_created", task_id, files=sorted(p.name for p in root.iterdir()))
    return root

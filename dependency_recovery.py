"""Validated dependency graph operations and selective downstream invalidation."""

import hashlib
import json


def dependency_graph(steps):
    """Return a validated step -> prerequisites graph; reject ambiguous plans."""
    if not isinstance(steps, list):
        raise ValueError("task steps must be a list")
    graph = {}
    for step in steps:
        if not isinstance(step, dict) or step.get("id") is None:
            raise ValueError("every plan step must be an object with an id")
        step_id = str(step["id"])
        if step_id in graph:
            raise ValueError(f"duplicate dependency step id: {step_id}")
        dependencies = step.get("depends_on", [])
        if not isinstance(dependencies, list):
            raise ValueError(f"depends_on for step {step_id} must be a list")
        graph[step_id] = [str(item) for item in dependencies]
    for step_id, dependencies in graph.items():
        if step_id in dependencies:
            raise ValueError(f"step {step_id} cannot depend on itself")
        missing = sorted(set(dependencies) - set(graph))
        if missing:
            raise ValueError(f"step {step_id} references missing dependencies: {', '.join(missing)}")

    # Stable DFS topological order; visiting detects cycles before any state mutation.
    visiting, visited, ordered = set(), set(), []

    def visit(step_id):
        if step_id in visiting:
            raise ValueError(f"dependency cycle detected at step {step_id}")
        if step_id in visited:
            return
        visiting.add(step_id)
        for dependency in graph[step_id]:
            visit(dependency)
        visiting.remove(step_id)
        visited.add(step_id)
        ordered.append(step_id)

    for step_id in graph:
        visit(step_id)
    return graph, ordered


def downstream_step_ids(steps, root_ids):
    """Return transitive descendants of known roots, excluding the roots."""
    graph, _ = dependency_graph(steps)
    roots = {str(item) for item in root_ids}
    unknown = sorted(roots - set(graph))
    if unknown:
        raise ValueError(f"unknown invalidation root(s): {', '.join(unknown)}")
    affected = set()
    changed = True
    while changed:
        changed = False
        for step_id, dependencies in graph.items():
            if step_id not in roots and step_id not in affected and any(
                dependency in roots or dependency in affected for dependency in dependencies
            ):
                affected.add(step_id)
                changed = True
    return affected


def order_steps(steps):
    """Return steps in stable dependency-first order without mutating the input."""
    _, ordered_ids = dependency_graph(steps)
    by_id = {str(step["id"]): step for step in steps}
    return [by_id[step_id] for step_id in ordered_ids]


def invalidate_downstream(state, root_ids, reason, timestamp=None):
    """Reset only descendants of roots and append one deterministic audit event."""
    if not isinstance(state, dict):
        raise ValueError("state must be an object")
    steps = state.get("steps")
    graph, _ = dependency_graph(steps)
    roots = sorted({str(item) for item in root_ids})
    if not roots:
        return []
    unknown = sorted(set(roots) - set(graph))
    if unknown:
        raise ValueError(f"unknown invalidation root(s): {', '.join(unknown)}")
    affected = downstream_step_ids(steps, roots)
    ordered = [str(step["id"]) for step in steps if str(step["id"]) in affected]
    by_id = {str(step["id"]): step for step in steps}

    changed_ids = []
    for step_id in ordered:
        step = by_id[step_id]
        marker = {"roots": roots, "reason": str(reason)}
        if step.get("done") or step.get("invalidation") != marker:
            changed_ids.append(step_id)
        step.update({
            "done": False,
            "attempts": 0,
            "last_error": "invalidated because an upstream dependency changed or failed",
            "status": "pending",
            "invalidation": marker,
        })
        for field in ("completed_at", "result", "last_output", "verification"):
            step.pop(field, None)

    if changed_ids:
        event = {
            "event": "dependency_invalidation",
            "root_step_ids": roots,
            "invalidated_step_ids": ordered,
            "reason": str(reason),
        }
        if timestamp is not None:
            event["ts"] = timestamp
        canonical = json.dumps(event, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        event["event_id"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        state.setdefault("history", []).append(event)
    return ordered

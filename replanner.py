"""Deterministic re-planning policy and safe plan replacement helpers."""

NON_REPLANNABLE_REASONS = (
    "budget", "max_total_hours", "max_total_steps", "max_relays",
    "token_budget", "max_llm_calls", "stale task state",
)


def replan_trigger(state):
    """Return a structured trigger, or None when replanning is not appropriate."""
    if not isinstance(state, dict):
        return None
    if int(state.get("replan_count", 0)) >= int(state.get("max_replans", 2)):
        return None
    status = state.get("status")
    reason = str(state.get("blocked_reason") or "")
    lowered = reason.lower()
    if any(marker in lowered for marker in NON_REPLANNABLE_REASONS):
        return None

    coherence = state.get("coherence_report")
    if isinstance(coherence, dict) and coherence.get("passed") is False:
        errors = [
            item for item in coherence.get("findings", [])
            if isinstance(item, dict) and item.get("severity") == "error"
        ]
        if errors:
            return {
                "kind": "coherence_failure",
                "reason": "Cross-file coherence validation failed.",
                "finding_codes": sorted({str(item.get("code", "UNKNOWN")) for item in errors}),
                "affected_paths": sorted({str(item.get("path")) for item in errors if item.get("path")}),
            }

    for step in state.get("steps", []):
        if not isinstance(step, dict) or step.get("done"):
            continue
        attempts = int(step.get("attempts", 0))
        maximum = int(state.get("max_step_retries", 2))
        if attempts >= maximum and step.get("last_error"):
            return {
                "kind": "repeated_step_failure",
                "reason": str(step.get("last_error"))[-1000:],
                "failed_step_id": str(step.get("id")),
                "affected_paths": [str(step.get("target_file"))] if step.get("target_file") else [],
            }
    if status == "blocked" and reason:
        return {"kind": "blocked_failure", "reason": reason[-1000:], "affected_paths": []}
    return None


def _dependency_graph(steps):
    from dependency_recovery import dependency_graph
    graph, _ = dependency_graph(steps)
    return graph


def _downstream_ids(steps, invalidated_ids):
    from dependency_recovery import downstream_step_ids
    roots = {str(item) for item in invalidated_ids}
    return roots | downstream_step_ids(steps, roots)


def apply_replanned_plan(state, proposed_steps, trigger):
    """Validate a complete candidate graph before atomically replacing task plan state."""
    if not isinstance(state, dict) or not isinstance(proposed_steps, list) or not proposed_steps:
        raise ValueError("state and a non-empty proposed plan are required")
    if len(proposed_steps) > 20:
        raise ValueError("replanned plan cannot exceed 20 steps")

    from dependency_recovery import dependency_graph, downstream_step_ids, invalidate_downstream

    old_steps = state.get("steps", [])
    dependency_graph(old_steps)  # Fail closed before any mutation.
    invalidated_roots = set()
    failed_id = trigger.get("failed_step_id") if isinstance(trigger, dict) else None
    if failed_id is not None:
        invalidated_roots.add(str(failed_id))
    affected_paths = set(trigger.get("affected_paths", [])) if isinstance(trigger, dict) else set()
    for step in old_steps:
        if isinstance(step, dict) and step.get("target_file") in affected_paths:
            invalidated_roots.add(str(step.get("id")))

    invalidated_ids = set(invalidated_roots)
    if invalidated_roots:
        invalidated_ids |= downstream_step_ids(old_steps, invalidated_roots)

    # Apply invalidation to an isolated candidate so a bad replacement plan
    # cannot leave the persisted task partially mutated.
    candidate_history = list(state.get("history", []))
    invalidation_state = {
        "steps": [dict(step) for step in old_steps],
        "history": candidate_history,
    }
    if invalidated_roots:
        invalidate_downstream(
            invalidation_state, invalidated_roots,
            "plan revised after failed or incoherent upstream work"
        )

    invalidated_by_id = {
        str(step.get("id")): step for step in invalidation_state["steps"]
        if isinstance(step, dict)
    }
    preserved = []
    for step in old_steps:
        item = dict(step)
        step_id = str(item.get("id"))
        if step_id == str(failed_id):
            continue
        if step_id in invalidated_ids:
            # Use the invalidation helper's complete reset, including stale outputs.
            item = dict(invalidated_by_id[step_id])
            item["last_error"] = None
        elif item.get("done"):
            preserved.append(item)
            continue
        else:
            continue
        preserved.append(item)

    used_ids = {str(item.get("id")) for item in preserved}
    new_steps = []
    id_map = {}
    for index, proposed in enumerate(proposed_steps, 1):
        if not isinstance(proposed, dict):
            raise ValueError("each replanned step must be an object")
        source_id = str(proposed.get("id", index))
        if source_id in id_map:
            raise ValueError(f"duplicate replanned source step ID: {source_id}")
        new_id = f"v{int(state.get('plan_version', 1)) + 1}-{source_id}"
        if new_id in used_ids:
            raise ValueError(f"duplicate replanned step ID: {new_id}")
        used_ids.add(new_id)
        id_map[source_id] = new_id
        item = dict(proposed)
        item["id"] = new_id
        item["done"] = False
        item["attempts"] = 0
        item["last_error"] = None
        new_steps.append(item)

    for item in new_steps:
        dependencies = item.get("depends_on", [])
        if not isinstance(dependencies, list):
            raise ValueError(f"depends_on for replanned step {item['id']} must be a list")
        item["depends_on"] = [id_map.get(str(dep), str(dep)) for dep in dependencies]

    # Reconnect the failed step's old identifier to its replacement. A revised
    # Planner may renumber source IDs (for example old "v2-8" -> proposed "8"),
    # so dependency remapping must use the failed deliverable path as the stable
    # identity rather than assuming the old ID appears verbatim in id_map.
    failed_step = next(
        (step for step in old_steps if str(step.get("id")) == str(failed_id)),
        None,
    )
    replacement_id = None
    if failed_step and failed_step.get("target_file"):
        replacement = next(
            (step for step in new_steps
             if step.get("target_file") == failed_step.get("target_file")),
            None,
        )
        if replacement:
            replacement_id = str(replacement["id"])

    def remap_dependency(dependency):
        dependency_id = str(dependency)
        if dependency_id == str(failed_id) and replacement_id is not None:
            return replacement_id
        return id_map.get(dependency_id, dependency_id)

    # Remap both replacement-plan edges and preserved downstream edges.
    for item in new_steps + preserved:
        dependencies = item.get("depends_on", [])
        if not isinstance(dependencies, list):
            raise ValueError(f"depends_on for replanned step {item.get('id')} must be a list")
        item["depends_on"] = [remap_dependency(dep) for dep in dependencies]

    candidate_steps = preserved + new_steps
    dependency_graph(candidate_steps)  # Includes preserved/new cross-plan edges.
    state["steps"] = candidate_steps
    state["history"] = invalidation_state["history"]
    state["plan_version"] = int(state.get("plan_version", 1)) + 1
    state["replan_count"] = int(state.get("replan_count", 0)) + 1
    state["status"] = "in_progress"
    state["blocked_reason"] = None
    state["coherence_report"] = None
    state.setdefault("history", []).append({
        "event": "plan_revised",
        "plan_version": state["plan_version"],
        "replan_count": state["replan_count"],
        "trigger": trigger,
        "preserved_completed_step_ids": [str(item.get("id")) for item in preserved if item.get("done")],
        "invalidated_step_ids": sorted(invalidated_ids),
        "new_step_ids": [str(item.get("id")) for item in new_steps],
    })
    return state

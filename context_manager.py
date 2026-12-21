"""Deterministic, bounded context selection for multi-run worker tasks."""

import copy
import hashlib
import json
import os
import re
from pathlib import Path

from task_budgets import estimate_message_tokens

DEFAULT_LIMITS = {
    "max_context_tokens": 12000,
    "max_context_chars": 48000,
    "max_file_chars": 12000,
    "max_total_file_chars": 24000,
    "max_history_events": 8,
    "max_summary_chars": 6000,
    "max_inventory_files": 250,
}
EXCLUDED_DIRS = {
    ".git", ".venv", "venv", "__pycache__", "node_modules", ".next",
    "dist", "build", ".pytest_cache", ".mypy_cache", ".cache", ".turbo",
    "coverage", ".terraform", ".aws", ".ssh", ".gnupg",
}
SOURCE_SUFFIXES = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".json", ".toml", ".yaml",
    ".yml", ".md", ".html", ".css", ".sql", ".sh", ".go", ".rs",
    ".java", ".php", ".dart",
}
PINNED_NAMES = {
    "readme.md", "pyproject.toml", "package.json", "requirements.txt",
    "cargo.toml", "go.mod", "composer.json", "pubspec.yaml", ".gitignore", ".dockerignore", ".editorconfig",
}


def _limits(state):
    supplied = state.get("context_limits", {})
    limits = dict(DEFAULT_LIMITS)
    if isinstance(supplied, dict):
        for key in limits:
            value = supplied.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                limits[key] = value
    return limits


def _safe_relative(path):
    candidate = Path(path)
    if candidate.is_absolute() or ".." in candidate.parts:
        return None
    normalized = candidate.as_posix()
    if not normalized or normalized == ".":
        return None
    if any(part in EXCLUDED_DIRS for part in candidate.parts):
        return None
    name = candidate.name.lower()
    if name in {".env", ".env.local", ".env.production", ".envrc", ".npmrc", ".pypirc", ".netrc", "credentials.json", "secrets.json", "id_rsa", "id_ed25519"} or name.startswith(("credentials.", "secrets.")):
        return None
    if name.startswith(".env.") and name not in {".env.example", ".env.sample", ".env.template"}:
        return None
    if candidate.suffix.lower() in {".pem", ".key", ".p12", ".pfx"}:
        return None
    return normalized


def repository_inventory(root=".", limit=250):
    """Return a bounded path-only inventory; never read the whole repository."""
    root = Path(root)
    paths = []
    for current, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in EXCLUDED_DIRS)
        relative_dir = Path(current).relative_to(root)
        for filename in sorted(files):
            path = (relative_dir / filename).as_posix()
            if Path(filename).suffix.lower() not in SOURCE_SUFFIXES and filename.lower() not in PINNED_NAMES:
                continue
            paths.append(path)
            if len(paths) >= limit:
                return paths
    return paths


def _terms(value):
    return set(re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", str(value or "").lower()))


def _imports_from_content(content):
    imports = set()
    for match in re.finditer(r"(?m)^\s*(?:from|import)\s+([A-Za-z_][A-Za-z0-9_.]*)", content):
        imports.add(match.group(1).split(".")[-1].lower())
    for match in re.finditer(r"""(?:require\(|from\s*)["']([^"']+)["']""", content):
        imports.add(Path(match.group(1)).stem.lower())
    return imports


def _read_bounded(path, limit, root="."):
    try:
        root_path = Path(root).resolve()
        candidate = Path(path)
        if candidate.is_symlink():
            return None
        resolved = candidate.resolve(strict=False)
        if not resolved.is_relative_to(root_path):
            return None
        if not resolved.is_file():
            return None
        if resolved.stat().st_size > limit * 8:
            return None
        return resolved.read_text(encoding="utf-8", errors="replace")[:limit]
    except (OSError, UnicodeError, RuntimeError):
        return None


def _select_relevant_files_uncached(state, step, root=".", limits=None):
    """Select target, declared dependencies, imported modules, and nearby manifests."""
    limits = limits or _limits(state)
    inventory = repository_inventory(root, limits["max_inventory_files"])
    target = _safe_relative(step.get("target_file"))
    if target is None:
        raise ValueError("context selection requires a safe target_file")

    completed = [item for item in state.get("steps", []) if item.get("done")]
    completed_by_id = {str(item.get("id")): item for item in completed}
    dependencies = step.get("depends_on", [])
    if not isinstance(dependencies, list):
        dependencies = []
    declared = step.get("context_files", [])
    if not isinstance(declared, list):
        declared = []
    selected = []

    def add(path, reason, score):
        normalized = _safe_relative(path)
        if normalized and normalized not in {entry["path"] for entry in selected}:
            selected.append({"path": normalized, "reason": reason, "score": score})

    add(target, "current target", 1000)
    for dependency in dependencies:
        prior = completed_by_id.get(str(dependency))
        if prior:
            add(prior.get("target_file"), "declared completed dependency", 950)
    for path in declared:
        add(path, "planner-declared context", 900)

    target_path = Path(root) / target
    target_content = _read_bounded(target_path, limits["max_file_chars"], root) or ""
    import_terms = _imports_from_content(target_content)
    target_terms = _terms(Path(target).stem + " " + step.get("title", "") + " " + state.get("goal", ""))
    target_parent = Path(target).parent

    ranked = []
    for path in inventory:
        if path == target:
            continue
        candidate = Path(path)
        basename = candidate.stem.lower()
        score = 0
        reason = "semantic/path relevance"
        if basename in import_terms:
            score += 180
            reason = "imported module"
        overlap = len(target_terms & _terms(candidate.stem))
        score += overlap * 12
        if candidate.parent == target_parent and overlap:
            score += 35
        if candidate.name.lower() in PINNED_NAMES:
            score += 35
        if score:
            ranked.append((score, path, reason))
    for score, path, reason in sorted(ranked, reverse=True):
        add(path, reason, score)

    # Completed deliverables are useful cross-step interfaces even when not imported yet.
    for prior in completed[-4:]:
        add(prior.get("target_file"), "recent completed deliverable", 120)

    selected.sort(key=lambda item: (-item["score"], item["path"]))
    result = []
    remaining = limits["max_total_file_chars"]
    for item in selected:
        if remaining <= 0:
            break
        allowance = min(limits["max_file_chars"], remaining)
        body = _read_bounded(Path(root) / item["path"], allowance, root)
        if body is None:
            continue
        result.append({**item, "content": body})
        remaining -= len(body)
    return result



_CONTEXT_SELECTION_CACHE = {}


def select_relevant_files(state, step, root=".", limits=None):
    """Cache selected context by plan/dependency identity and repository file versions."""
    limits = limits or _limits(state)
    root_path = Path(root).resolve()
    inventory = repository_inventory(root_path, limits["max_inventory_files"])
    signatures = []
    for relative in inventory:
        path = root_path / relative
        try:
            stat = path.stat()
            signatures.append((relative, stat.st_mtime_ns, stat.st_size))
        except OSError:
            signatures.append((relative, None, None))
    dependencies = step.get("depends_on", [])
    if not isinstance(dependencies, list):
        dependencies = []
    completed = {
        str(item.get("id")): item.get("target_file")
        for item in state.get("steps", []) if item.get("done")
    }
    dependency_identity = [
        (str(identifier), completed.get(str(identifier)))
        for identifier in dependencies
    ]
    key_data = {
        "root": str(root_path),
        "target": step.get("target_file"),
        "step_id": str(step.get("id")),
        "plan_version": state.get("plan_version", 1),
        "dependencies": dependency_identity,
        "context_files": step.get("context_files", []),
        "goal": state.get("goal", ""),
        "limits": limits,
        "inventory": signatures,
    }
    key = hashlib.sha256(
        json.dumps(key_data, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()
    cached = _CONTEXT_SELECTION_CACHE.get(key)
    if cached is not None:
        return copy.deepcopy(cached)
    result = _select_relevant_files_uncached(state, step, root_path, limits)
    if len(_CONTEXT_SELECTION_CACHE) >= 128:
        _CONTEXT_SELECTION_CACHE.pop(next(iter(_CONTEXT_SELECTION_CACHE)))
    _CONTEXT_SELECTION_CACHE[key] = copy.deepcopy(result)
    return result

def rolling_summary(state, max_chars=6000):
    """Build a deterministic compact summary from current persisted project state."""
    completed = []
    pending = []
    for step in state.get("steps", []):
        item = (
            f"Step {step.get('id')}: {step.get('title', '')} "
            f"(file: {step.get('target_file', '')})"
        )
        (completed if step.get("done") else pending).append(item)
    decisions = state.get("context_decisions", [])
    if not isinstance(decisions, list):
        decisions = []
    sections = [
        "PROJECT GOAL: " + str(state.get("goal", "")),
        "PROJECT STATUS: " + str(state.get("status", "unknown")),
        "COMPLETED WORK:\n" + ("\n".join("- " + item for item in completed[-30:]) or "- None yet"),
        "REMAINING WORK:\n" + ("\n".join("- " + item for item in pending[:30]) or "- None"),
        "PERSISTED DECISIONS:\n" + ("\n".join("- " + str(item) for item in decisions[-12:]) or "- None recorded"),
    ]
    summary = "\n\n".join(sections)
    return summary[-max_chars:] if len(summary) > max_chars else summary


def relevant_history(state, step, max_events=8):
    """Select recent history events that overlap the current step's identifiers."""
    history = state.get("history", [])
    if not isinstance(history, list):
        return []
    terms = _terms(
        str(step.get("title", "")) + " " + str(step.get("target_file", "")) +
        " " + str(step.get("id", "")) + " " + str(state.get("goal", ""))
    )
    scored = []
    for index, event in enumerate(history):
        if not isinstance(event, dict):
            continue
        serialized = json.dumps(event, ensure_ascii=False, sort_keys=True)
        overlap = len(terms & _terms(serialized))
        if overlap:
            scored.append((overlap, index, event))
    if not scored:
        return history[-max_events:]
    chosen = sorted(scored, key=lambda item: (item[0], item[1]), reverse=True)[:max_events]
    return [item[2] for item in sorted(chosen, key=lambda item: item[1])]


def build_step_context(state, step, root="."):
    limits = _limits(state)
    summary = rolling_summary(state, limits["max_summary_chars"])
    files = select_relevant_files(state, step, root, limits)
    history = relevant_history(state, step, limits["max_history_events"])
    payload = {
        "goal": state.get("goal", ""),
        "project_summary": summary,
        "recent_relevant_history": history,
        "relevant_files": files,
        "step": step.get("title", ""),
        "step_id": step.get("id"),
        "target_file": step.get("target_file"),
        "existing_target_content": next(
            (item["content"] for item in files if item["path"] == step.get("target_file")),
            None,
        ),
        "verify": step.get("verify"),
        "last_error": step.get("last_error"),
        "validation_error": step.get("last_error"),
        "builder_instruction": (
            "Use the project summary and only the relevant files supplied. "
            "Preserve established interfaces and completed work. Return the complete target file."
        ),
    }
    encoded = json.dumps(payload, ensure_ascii=False)
    # Keep the target's complete current contents in its dedicated field rather
    # than duplicating the same bytes in relevant_files.
    target_content = next(
        (item["content"] for item in files if item["path"] == step.get("target_file")),
        None,
    )
    payload["relevant_files"] = [
        item for item in files if item["path"] != step.get("target_file")
    ]
    payload["existing_target_content"] = target_content

    # Enforce the token budget, not just a character budget. The estimator is
    # deliberately rerun after each deterministic reduction so a large source
    # file or multilingual text cannot bypass the configured model-context cap.
    def encode_payload():
        return json.dumps(payload, ensure_ascii=False)

    encoded = encode_payload()
    if len(encoded) > limits["max_context_chars"]:
        payload["recent_relevant_history"] = []
        payload["project_summary"] = summary[-min(2000, limits["max_summary_chars"]):]
        encoded = encode_payload()

    estimated = estimate_message_tokens([{"role": "user", "content": encoded}]) + 800
    if estimated > limits["max_context_tokens"]:
        payload["recent_relevant_history"] = []
        encoded = encode_payload()
        estimated = estimate_message_tokens([{"role": "user", "content": encoded}]) + 800

    # Remove lowest-ranked supporting files first, never the current target.
    target_path = step.get("target_file")
    while estimated > limits["max_context_tokens"]:
        removable = list(range(len(payload["relevant_files"])))
        if not removable:
            break
        payload["relevant_files"].pop(removable[-1])
        encoded = encode_payload()
        estimated = estimate_message_tokens([{"role": "user", "content": encoded}]) + 800

    # Reduce summary only after irrelevant supporting files have been removed.
    summary_text = payload.get("project_summary", "")
    while estimated > limits["max_context_tokens"] and len(summary_text) > 500:
        summary_text = summary_text[len(summary_text) // 4:]
        payload["project_summary"] = summary_text
        encoded = encode_payload()
        estimated = estimate_message_tokens([{"role": "user", "content": encoded}]) + 800

    if len(encoded) > limits["max_context_chars"]:
        raise ValueError("minimum Builder context exceeds max_context_chars")
    if estimated > limits["max_context_tokens"]:
        raise ValueError(
            f"minimum Builder context requires approximately {estimated} tokens; "
            f"limit is {limits['max_context_tokens']}"
        )
    state["context_summary"] = summary
    state["context_metrics"] = {
        "last_step_id": step.get("id"),
        "context_chars": len(encoded),
        "estimated_context_tokens": estimated,
        "files_included": [item["path"] for item in payload["relevant_files"]],
        "history_events_included": len(payload["recent_relevant_history"]),
    }
    return encoded


def build_planner_context(state, root="."):
    limits = _limits(state)
    inventory = repository_inventory(root, limits["max_inventory_files"])
    summary = rolling_summary(state, limits["max_summary_chars"])
    overview_files = []
    overview_remaining = min(8000, limits["max_total_file_chars"])
    for path in inventory:
        if Path(path).name.lower() not in PINNED_NAMES or overview_remaining <= 0:
            continue
        body = _read_bounded(Path(root) / path, min(2000, overview_remaining), root)
        if body is not None:
            overview_files.append({"path": path, "content": body})
            overview_remaining -= len(body)
    payload = {
        "goal": state.get("goal", ""),
        "project_summary": summary,
        "completed_commands": state.get("done_commands", [])[:30],
        "repository_file_inventory": inventory,
        "project_overview_files": overview_files,
        "planner_output_contract": {
            "steps": "1-20 implementation steps",
            "target_file": "one relative path to a task deliverable per step",
            "forbidden_targets": [
                "state.json", "state.json.tmp", "repo_map.md", "done.md",
                ".git/**", ".github/**", "worker_loop.py", "config.json"
            ],
            "forbidden_steps": [
                "state updates", "commits", "pushes", "reports", "dispatches",
                "workflow or secret changes"
            ],
        },
    }
    encoded = json.dumps(payload, ensure_ascii=False)
    if len(encoded) > limits["max_context_chars"]:
        payload["repository_file_inventory"] = inventory[:80]
        payload["project_summary"] = summary[-2000:]
        encoded = json.dumps(payload, ensure_ascii=False)
    estimated = estimate_message_tokens([{"role": "user", "content": encoded}]) + 800
    if len(encoded) > limits["max_context_chars"] or estimated > limits["max_context_tokens"]:
        raise ValueError("Planner context exceeds configured context budget")
    state["context_summary"] = summary
    state["context_metrics"] = {
        "phase": "planner",
        "context_chars": len(encoded),
        "estimated_context_tokens": estimated,
        "inventory_files": len(payload["repository_file_inventory"]),
    }
    return encoded

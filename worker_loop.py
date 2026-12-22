#!/usr/bin/env python3
import os, json, subprocess, shutil, uuid, datetime, sys, re, time, tempfile
from pathlib import Path, PurePosixPath
from openai import OpenAI
from worker_recovery import reconcile_blocked_state
from worker_safety import atomic_write_json, atomic_write_text, validate_relative_target
from execution_hardening import retry_delay_seconds, retryable_provider_error, run_isolated_command
from worker_reporting import build_report_payload
from task_state import load_current_state, load_task_state, save_partitioned_state
from task_budgets import BudgetExceeded, build_continuation_payload, prepare_llm_call, settle_llm_call
from context_manager import build_planner_context, build_step_context
from coherence_checker import check_coherence
from replanner import replan_trigger, apply_replanned_plan
from dependency_recovery import order_steps
from verification_harness import run_verification
from dependency_provisioning import (
    DependencyProvisionError, provision_declared, verification_environment,
    classify_missing_dependency, install_allowlisted, builder_dependency_feedback,
    retry_with_builder_correction,
)
from observability import emit_event, write_task_artifacts
from b2_workspace import B2Workspace, WorkspaceError, is_reserved_workspace_path, migrate_legacy_checkout, requires_legacy_migration, validate_workspace_changes
from planner_resilience import (
    PLANNER_REASONING_EFFORT,
    planner_error_is_retryable,
    planner_output_token_limit,
    planner_response_is_empty,
    builder_output_token_limit,
    builder_error_is_retryable,
)
from runtime_budget import configure_deadline, remaining_timeout, remaining_seconds, RuntimeBudgetExpired
from task_runtime_budget import account_active_runtime, task_runtime_exceeded
from worker_preflight import (
    parse_max_run_seconds,
    resolve_max_steps_per_run,
    validate_plan_size,
)

LLM_API_KEY = os.environ["LLM_API_KEY"].strip()
LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "https://wekoya-api.wekoya.tech/v1").strip()
LLM_MODEL = os.environ.get("LLM_MODEL", "deepseek-v4.1-flash").strip()
GH_PAT = os.environ["GH_PAT"]
OWNER = os.environ["REPO_OWNER"]
REPO_NAME = os.environ["GITHUB_REPOSITORY"].split("/")[-1]
AGENT_ID = REPO_NAME.replace("sub-agent-", "")
TASK = os.environ.get("TASK", "").strip()
TASK_ID = os.environ.get("TASK_ID", "").strip()
PROJECT_ID = os.environ.get("PROJECT_ID", "").strip()
EVENT = os.environ.get("EVENT", "manual")
STATE_PATH = "state.json"
WORKSPACE_ROOT = Path.cwd()
PROJECT_WORKSPACE = None
_last_accounted_monotonic = None


def initialize_workspace(state, deadline=None):
    """Restore the project snapshot from B2 before planning, building, or recovery."""
    global WORKSPACE_ROOT, PROJECT_WORKSPACE
    persisted_project_id = state.get("project_id")
    legacy_task_state = requires_legacy_migration(state)
    if persisted_project_id and PROJECT_ID and persisted_project_id != PROJECT_ID:
        raise WorkspaceError("dispatched project_id does not match the persisted task project")
    project_id = persisted_project_id or PROJECT_ID or state.get("task_id")
    if not project_id:
        raise WorkspaceError("task has no project_id or task_id for workspace isolation")
    state["project_id"] = project_id
    if legacy_task_state:
        state["legacy_workspace_migration_pending"] = True
    if PROJECT_WORKSPACE is not None:
        if PROJECT_WORKSPACE.project_id != project_id:
            raise WorkspaceError("one worker run cannot switch project workspaces")
        return PROJECT_WORKSPACE
    runner_temp = Path(os.environ.get("RUNNER_TEMP", tempfile.gettempdir()))
    workspace_path = runner_temp / "agent-project-workspaces" / f"{project_id}-{state['task_id']}"
    workspace = B2Workspace.from_env(project_id, workspace_path)
    restored_files = workspace.restore(deadline=deadline)
    migrated_files = 0
    if legacy_task_state:
        if restored_files == 0:
            migrated_files = migrate_legacy_checkout(workspace, state, Path.cwd())
            if migrated_files:
                workspace.publish(deadline=deadline)
                emit_event("legacy_project_files_migrated", state.get("task_id"), project_id=project_id, files_migrated=migrated_files)
        state["legacy_workspace_migration_pending"] = False
    WORKSPACE_ROOT = workspace_path.resolve()
    PROJECT_WORKSPACE = workspace
    state["workspace_backend"] = "backblaze_b2"
    emit_event("project_workspace_restored", state.get("task_id"), project_id=project_id, files_restored=restored_files, backend="backblaze_b2")
    return workspace

client = OpenAI(api_key=LLM_API_KEY, base_url=LLM_BASE_URL, max_retries=0, timeout=120.0)

PLANNER_SYSTEM = """You are the Planner for a project workspace worker. Return a plan of 1-25 implementation steps.
Every step must create or update one ordinary deliverable file and include one verification command that exits 0 only when that file is correct. Verification must be a single executable plus arguments; do not use shell pipes, redirects, chaining, substitutions, or other shell syntax. When useful, include optional context_files (relative paths to existing interfaces/contracts) and depends_on (prior step IDs) so the worker can retrieve exact dependencies.
CRITICAL FILE SAFETY RULES:
- NEVER set target_file to anything inside .git/.
- NEVER create a step to update state, commit, push, report, dispatch, or modify workflow/secrets/swarm infrastructure. The runtime handles those operations.
- Do not target worker_loop.py, boss scripts, config.json, or any .github/ path unless the user task explicitly requires that exact file.
- target_file must be a relative path inside the persistent project workspace for a deliverable explicitly required by the task.
- One target_file per step. Reusing the same deliverable file in multiple steps is allowed.
Use the supplied project workspace inventory and existing files to understand interfaces; do not re-plan work already done.
If done.md has a done_commands block, incorporate those checks into the final step verify command where practical; do not create a file for the checks themselves.
Output exactly ONE compact JSON object and nothing else:
{"steps":[{"id":1,"title":"...","target_file":"relative/path.ext","verify":"..."}]}
Rules: 1-25 steps; every step must have title, target_file, and verify. Never include reserved/system files. Do not repeat the object.
No markdown fences, explanations, commentary, or trailing content."""

BUILDER_SYSTEM = """You are the Builder. Produce the complete file for the current step.
Output ONLY JSON: {"path":"...","content":"...","done":true}
`content` is the complete file contents. No markdown fences, no prose.
The content must be valid, executable source for the target file's language.
For Python files, ensure all strings, quotes, brackets, indentation, and syntax are valid.
If existing_target_content is provided, preserve its working functionality and extend or correct it for this step; do not discard earlier completed work.
If last_error or validation_error is present, treat it as a required correction: identify the exact cause, fix it, and return the complete corrected file. Do not repeat the invalid content.
Use only the supplied relevant_files as source context; preserve their public interfaces and established contracts. The project_summary and recent_relevant_history describe work completed in previous steps and runs. Only create/modify the current step's target file."""

def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")


def parse_time(value):
    if not value:
        raise ValueError("missing timestamp")
    parsed = datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed.astimezone(datetime.timezone.utc)


def safe_target_path(value, root=None):
    normalized = validate_relative_target(value, root or WORKSPACE_ROOT)
    if is_reserved_workspace_path(normalized):
        raise ValueError(f"target_file is reserved or sensitive: {normalized}")
    return normalized


def validate_plan(steps, root=None):
    validate_plan_size(steps)
    seen_ids = set()
    for index, step in enumerate(steps, start=1):
        if not isinstance(step, dict):
            raise ValueError(f"Planner step {index} must be an object")
        step_id = str(step.get("id", index))
        if step_id in seen_ids:
            raise ValueError(f"duplicate Planner step id: {step_id}")
        seen_ids.add(step_id)
        target = safe_target_path(step.get("target_file"), root)
        step["id"] = step.get("id", index)
        step["target_file"] = target
        if not isinstance(step.get("verify"), str) or not step["verify"].strip():
            raise ValueError(f"step {step_id} must define a verification command")
        step.setdefault("attempts", 0)
        step.setdefault("done", False)
        step.setdefault("last_error", None)
    return steps

def set_output(key, value):
    with open(os.environ["GITHUB_OUTPUT"], "a") as f:
        f.write(f"{key}={value}\n")

def set_multiline_output(key, value):
    delimiter = f"OUTPUT_{uuid.uuid4().hex}"
    if delimiter in value:
        raise ValueError("multiline output contains its generated delimiter")
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
        f.write(f"{key}<<{delimiter}\n{value}\n{delimiter}\n")


def load_state():
    if EVENT == "resume_blocked":
        if not TASK_ID:
            return None
        return load_task_state(TASK_ID, ".", STATE_PATH)
    return load_current_state(".", STATE_PATH)

def commit_checkpoint(extra_paths=None):
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return
    branch = os.environ.get("GITHUB_REF_NAME", "main")
    paths = [STATE_PATH] + list(extra_paths or [])
    subprocess.run(["git", "add", "--", *paths], check=True)
    staged = subprocess.run(["git", "diff", "--cached", "--quiet"])
    if staged.returncode == 0:
        return
    if staged.returncode != 1:
        raise RuntimeError("unable to inspect staged checkpoint changes")
    subprocess.run(
        ["git", "commit", "-m", f"checkpoint: {state_checkpoint_label()}"],
        check=True,
    )
    subprocess.run(["git", "push", "origin", branch], check=True, timeout=90)


def state_checkpoint_label():
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            snapshot = json.load(f)
        return f"{snapshot.get('task_id', 'unknown')} {snapshot.get('status', 'unknown')}"
    except Exception:
        return now()


def save_state(state, include_paths=None):
    global _last_accounted_monotonic
    current_monotonic = time.monotonic()
    if _last_accounted_monotonic is not None:
        account_active_runtime(
            state, max(0.0, current_monotonic - _last_accounted_monotonic)
        )
    _last_accounted_monotonic = current_monotonic
    state["last_updated"] = now()
    state["history"] = state.get("history", [])[-30:]
    task_directory = save_partitioned_state(state, ".")
    atomic_write_json(STATE_PATH, state)
    partition_path = task_directory.relative_to(Path.cwd()).as_posix()
    emit_event("state_checkpoint", state.get("task_id"), status=state.get("status"), steps_done=sum(1 for item in state.get("steps", []) if item.get("done")), steps_total=len(state.get("steps", [])), history_events=len(state.get("history", [])))
    commit_checkpoint([partition_path, "state/current.json", *(include_paths or [])])


def fresh_state(task, task_id):
    max_steps_per_run = resolve_max_steps_per_run(
        task_id,
        os.environ.get("PRE_RUN_TEST_TASK_ID", "").strip(),
        os.environ.get("PRE_RUN_TEST_MAX_STEPS_PER_RUN"),
    )
    return {
        "task_id": task_id,
        "project_id": PROJECT_ID or task_id,
        "goal": task,
        "status": "pending",
        "steps": [],
        "max_step_retries": 2,
        "relay_count": 0,
        "max_relays": 20,
        "max_total_hours": 12,
        "max_steps_per_run": max_steps_per_run,
        "max_total_steps": 120,
        "plan_version": 1,
        "replan_count": 0,
        "max_replans": int(os.environ.get("MAX_REPLANS", "2")),
        "total_steps_executed": 0,
        "token_budget": int(os.environ.get("MAX_TOKENS", "3000000")),
        "max_llm_calls": int(os.environ.get("MAX_LLM_CALLS", "60")),
        "llm_calls_used": 0,
        "reserved_tokens": 0,
        "usage_unavailable": False,
        "started_at": now(),
        "last_updated": now(),
        "blocked_reason": None,
        "history": [],
        "token_usage": {"input": 0, "output": 0},
        "context_limits": {
            "max_context_tokens": int(os.environ.get("MAX_CONTEXT_TOKENS", "12000")),
            "max_context_chars": int(os.environ.get("MAX_CONTEXT_CHARS", "48000")),
            "max_file_chars": int(os.environ.get("MAX_CONTEXT_FILE_CHARS", "12000")),
            "max_total_file_chars": int(os.environ.get("MAX_CONTEXT_TOTAL_FILE_CHARS", "24000")),
            "max_history_events": int(os.environ.get("MAX_CONTEXT_HISTORY_EVENTS", "8")),
            "max_summary_chars": int(os.environ.get("MAX_CONTEXT_SUMMARY_CHARS", "6000")),
            "max_inventory_files": int(os.environ.get("MAX_CONTEXT_INVENTORY_FILES", "250")),
        },
    }

def add_usage(state, usage):
    if usage is None:
        return
    state.setdefault("token_usage", {"input": 0, "output": 0})
    state["token_usage"]["input"] += usage.prompt_tokens or 0
    state["token_usage"]["output"] += usage.completion_tokens or 0

def extract_json(text, max_chars=50000):
    """Extract the first complete JSON object without swallowing trailing output.

    Providers occasionally append a second object or explanatory text. Decode one
    balanced object deterministically, then let the caller validate its schema.
    """
    if not isinstance(text, str):
        raise TypeError("model response must be text")
    if len(text) > max_chars:
        raise ValueError(
            f"model JSON response exceeded {max_chars} characters "
            f"(received {len(text)})"
        )

    t = text.strip()
    if t.startswith("```"):
        lines = t.splitlines()
        if lines and lines[0].lstrip().startswith("```"):
            lines = lines[1:]
        t = "\n".join(lines).strip()
        if t.endswith("```"):
            t = t[:-3].rstrip()

    start = t.find("{")
    if start < 0:
        raise ValueError("model response did not contain a JSON object")

    try:
        value, end = json.JSONDecoder().raw_decode(t, start)
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"model response contains an incomplete or invalid JSON object: {exc}"
        ) from exc

    if not isinstance(value, dict):
        raise ValueError("model response JSON root must be an object")

    trailing = t[end:].strip()
    if trailing:
        print(
            f"[json] ignored {len(trailing)} trailing characters after first "
            "complete JSON object"
        )
    return json.dumps(value, ensure_ascii=False)

def call_llm(system, user, max_tokens):
    r = client.chat.completions.create(
        model=LLM_MODEL,
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        max_tokens=max_tokens,
        temperature=0.2,
    )
    return r.choices[0].message.content, r.usage

def run_cmd(cmd, timeout=300, cwd=None, env=None):
    """Run one bounded verification command without a shell or inherited secrets."""
    try:
        ceiling = int(os.environ.get("MAX_VERIFY_TIMEOUT_SECONDS", "300"))
    except ValueError as exc:
        raise ValueError("MAX_VERIFY_TIMEOUT_SECONDS must be an integer") from exc
    if not 1 <= ceiling <= 1800:
        raise ValueError("MAX_VERIFY_TIMEOUT_SECONDS must be between 1 and 1800")
    bounded_timeout = min(max(1, int(timeout)), ceiling, max(1, int(remaining_timeout(ceiling))))
    if shutil.which("rtk") and not cmd.lstrip().startswith("rtk "):
        cmd = "rtk " + cmd
    return run_isolated_command(cmd, bounded_timeout, cwd=cwd or WORKSPACE_ROOT, env=env)

def verify_with_dependency_recovery(state, step, root, deadline=None):
    """Provision declared dependencies, then safely recover missing imports once."""
    root = Path(root).resolve()
    provision = provision_declared(root, timeout=min(600, max(30, int(remaining_timeout(600)))))
    emit_event(
        "project_dependencies_provisioned", state.get("task_id"),
        manifests=provision.get("manifests"), installed=provision.get("installed"),
        status=provision.get("status"),
    )
    env = verification_environment(root)
    rc, output = run_cmd(step["verify"], cwd=root, env=env)
    recovered = set()
    builder_corrections = 0
    while rc != 0:
        missing = classify_missing_dependency(output, root)
        if not missing:
            break
        language, name = missing["language"], missing["name"]
        key = (language, name)
        if missing["allowlisted"] and key not in recovered:
            record = install_allowlisted(language, name, root, timeout=min(300, max(30, int(remaining_timeout(300)))))
            recovered.add(key)
            emit_event(
                "dependency_auto_installed", state.get("task_id"),
                language=language, dependency=name, package=record["package"],
                declared_by_builder=False,
            )
            print(f"[dependencies] auto-installed allowlisted {language} dependency {name}; Builder did not declare it")
            env = verification_environment(root)
            rc, output = run_cmd(step["verify"], cwd=root, env=env)
            continue
        if not missing["allowlisted"] and builder_corrections == 0:
            emit_event(
                "undeclared_dependency_rejected", state.get("task_id"),
                language=language, dependency=name, installed=False,
            )
            print(f"[dependencies] rejected unknown dependency {name}; not installed; requesting Builder correction")

            def apply_builder_correction(feedback):
                step["last_error"] = feedback
                builder(state, step, root=root)
                PROJECT_WORKSPACE.publish(deadline=deadline)

            def reprovision_after_correction():
                corrected = provision_declared(
                    root, timeout=min(600, max(30, int(remaining_timeout(600))))
                )
                emit_event(
                    "project_dependencies_reprovisioned_after_builder_correction",
                    state.get("task_id"), installed=corrected.get("installed"),
                    status=corrected.get("status"),
                )

            def reverify_after_correction():
                corrected_env = verification_environment(root)
                return run_cmd(step["verify"], cwd=root, env=corrected_env)

            rc, output = retry_with_builder_correction(
                language, name, apply_builder_correction,
                reprovision_after_correction, reverify_after_correction,
            )
            builder_corrections += 1
            continue
        if not missing["allowlisted"]:
            output = f"undeclared_dependency: {name}. Package was not installed. " + output
        break
    return rc, output


def repo_map():
    path = "repo_map.md"
    if not os.path.exists(path):
        subprocess.run(["skeletree", "-o", "repo_map.md", "--max-files", "2000"], check=False)
    return open(path).read() if os.path.exists(path) else ""

def load_done_md():
    return open("done.md").read() if os.path.exists("done.md") else ""

def done_commands():
    text = load_done_md()
    marker = "```done_commands"
    if marker not in text:
        return []
    block = text.split(marker, 1)[1].split("```", 1)[0]
    return [line.strip() for line in block.splitlines() if line.strip() and not line.strip().startswith("#")]

def build_builder_context(state, step, root=None):
    return build_step_context(state, step, root or WORKSPACE_ROOT)

def safe_response_excerpt(value, limit=1000):
    text = str(value or "")
    text = re.sub(
        r"(?i)(api[_-]?key|authorization|bearer|access[_-]?token)(\s*[:=]\s*)[^\s,;]+",
        r"\1\2[REDACTED]",
        text,
    )
    text = "".join(ch if ch.isprintable() or ch in "\n\t" else " " for ch in text)
    return text[:limit]


def planner(state, max_attempts=2, root=None):
    root = root or WORKSPACE_ROOT
    state["done_commands"] = done_commands()
    prompt = build_planner_context(state, root)
    replan_context = state.get("replan_context")
    if isinstance(replan_context, dict):
        prompt += (
            "\n\nREPLANNING REQUIRED: This is plan revision "
            + str(int(state.get("plan_version", 1)) + 1)
            + ". Preserve all previously completed work. Address this failure without repeating "
            "the failed approach. Trigger details: "
            + json.dumps(replan_context, ensure_ascii=False, sort_keys=True)
            + ". Return only the new unfinished implementation steps."
        )
    validation_feedback = None
    last_error = "unknown Planner error"
    previous_finish_reason = None

    for attempt in range(1, max_attempts + 1):
        raw = None
        status = None
        content_type = "unknown"
        response_body = ""
        empty_completion = False
        invalid_json_response = False
        finish_reason = None
        prompt_tokens = None
        completion_tokens = None
        out = None
        try:
            messages = [
                {"role": "system", "content": PLANNER_SYSTEM},
                {"role": "user", "content": (
                    prompt if validation_feedback is None else
                    prompt + "\n\nIMPORTANT: Your previous plan was rejected by deterministic validation. Correct this exact error and return a complete corrected JSON plan. Do not repeat the invalid target or add infrastructure/state steps. Validation error: " + validation_feedback
                )},
            ]
            requested_output_tokens = planner_output_token_limit(
                attempt, previous_finish_reason
            )
            output_limit, reservation = prepare_llm_call(
                state, messages, requested_output_tokens
            )
            save_state(state)
            raw = client.chat.completions.with_raw_response.create(
                model=LLM_MODEL,
                messages=messages,
                max_tokens=output_limit,
                temperature=0.2,
                extra_body={"reasoning_effort": PLANNER_REASONING_EFFORT},
                timeout=remaining_timeout(120),
            )
            status = raw.status_code
            content_type = raw.headers.get("content-type", "unknown")
            response_body = raw.text or ""
            response = raw.parse()

            if not response.choices:
                raise ValueError("Planner API response contained no choices")
            choice = response.choices[0]
            finish_reason = getattr(choice, "finish_reason", None)
            usage = response.usage
            prompt_tokens = getattr(usage, "prompt_tokens", None)
            completion_tokens = getattr(usage, "completion_tokens", None)
            settle_llm_call(state, reservation, usage)
            save_state(state)
            out = choice.message.content
            if planner_response_is_empty(out):
                empty_completion = True
                raise ValueError("Planner returned empty message content")

            try:
                data = json.loads(extract_json(out))
            except (ValueError, TypeError) as exc:
                invalid_json_response = True
                raise ValueError(f"Planner returned invalid JSON: {exc}") from exc

            steps = validate_plan(data.get("steps") if isinstance(data, dict) else None, root)
            print(
                f"[planner] success attempt={attempt}/{max_attempts} "
                f"http_status={status} content_type={content_type}"
            )
            emit_event("planner_completed", state.get("task_id"), attempts=attempt, planned_steps=len(steps))
            return steps

        except (BudgetExceeded, RuntimeBudgetExpired):
            raise
        except Exception as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            if finish_reason is not None:
                previous_finish_reason = finish_reason
            # Feed deterministic schema/path rejections into the next attempt.
            # Repeating the same prompt caused identical reserved-path failures.
            if (
                not empty_completion
                and isinstance(exc, (ValueError, TypeError, json.JSONDecodeError))
            ):
                validation_feedback = safe_response_excerpt(last_error, 500)
            error_response = getattr(exc, "response", None)
            if error_response is not None:
                status = getattr(error_response, "status_code", status)
                headers = getattr(error_response, "headers", {})
                content_type = headers.get("content-type", content_type)
                try:
                    response_body = error_response.text or response_body
                except Exception:
                    pass
            if not response_body:
                response_body = getattr(exc, "body", "") or ""

            excerpt = safe_response_excerpt(response_body)
            retryable = planner_error_is_retryable(
                exc,
                empty_completion=empty_completion,
                invalid_json_response=invalid_json_response,
                finish_reason=finish_reason,
            )
            emit_event(
                "planner_attempt_failed", state.get("task_id"),
                attempt=attempt, http_status=status,
                error=safe_response_excerpt(last_error, 500),
                retryable=retryable, finish_reason=finish_reason or "unknown",
                prompt_tokens=prompt_tokens, completion_tokens=completion_tokens,
                response_chars=len(out) if isinstance(out, str) else 0,
                invalid_json_response=invalid_json_response,
            )
            print(
                f"[planner] attempt={attempt}/{max_attempts} failed "
                f"http_status={status if status is not None else 'unavailable'} "
                f"content_type={content_type} finish_reason={finish_reason or 'unknown'} "
                f"prompt_tokens={prompt_tokens} completion_tokens={completion_tokens} "
                f"error={safe_response_excerpt(last_error, 300)} "
                f"response_body={excerpt!r}"
            )

            headers = getattr(error_response, "headers", {}) if error_response is not None else {}
            if attempt >= max_attempts or not retryable:
                break
            delay = retry_delay_seconds(headers, attempt)
            print(
                f"[planner] retrying after {delay}s "
                f"with_validation_feedback={validation_feedback is not None}"
            )
            time.sleep(delay)

    raise RuntimeError(
        f"Planner failed after {attempt} attempt(s): {safe_response_excerpt(last_error, 300)}"
    )

def builder(state, step, max_attempts=2, root=None):
    """Generate and validate one complete deliverable, retrying malformed/truncated JSON.

    Every paid response is checkpointed before parsing so failed generations are
    still included in token accounting. A retry receives the exact parse/validation
    failure and a larger output allowance when the provider reports truncation.
    """
    root = root or WORKSPACE_ROOT
    context = build_builder_context(state, step, root)
    validation_feedback = None
    last_error = "unknown Builder error"
    previous_finish_reason = None

    for attempt in range(1, max_attempts + 1):
        raw = None
        finish_reason = "unknown"
        invalid_json_response = False
        max_tokens = builder_output_token_limit(attempt, previous_finish_reason)
        user_content = context
        if validation_feedback:
            user_content += (
                "\n\nCORRECTION REQUIRED: Your previous response could not be accepted. "
                "Return the complete corrected JSON object for the same target file. "
                "Do not truncate the content. Exact failure: " + validation_feedback
            )
        try:
            messages = [
                {"role": "system", "content": BUILDER_SYSTEM},
                {"role": "user", "content": user_content},
            ]
            output_limit, reservation = prepare_llm_call(state, messages, max_tokens)
            save_state(state)
            raw = client.chat.completions.with_raw_response.create(
                model=LLM_MODEL,
                messages=messages,
                max_tokens=output_limit,
                temperature=0.2,
                timeout=remaining_timeout(120),
            )
            response = raw.parse()
            usage = response.usage
            settle_llm_call(state, reservation, usage)
            save_state(state)

            if not response.choices:
                raise ValueError("Builder API response contained no choices")
            choice = response.choices[0]
            finish_reason = getattr(choice, "finish_reason", None) or "unknown"
            out = choice.message.content
            if not isinstance(out, str) or not out.strip():
                raise ValueError(
                    f"Builder returned empty content (finish_reason={finish_reason})"
                )
            if finish_reason == "length":
                raise ValueError(
                    f"Builder response was truncated at max_tokens={max_tokens} "
                    f"(finish_reason=length)"
                )

            try:
                data = json.loads(extract_json(out, max_chars=100000))
            except (json.JSONDecodeError, TypeError, ValueError) as exc:
                invalid_json_response = True
                raise ValueError(
                    f"Builder returned invalid or incomplete JSON "
                    f"(finish_reason={finish_reason}): {exc}; "
                    f"response_chars={len(out)}; excerpt={safe_response_excerpt(out, 500)!r}"
                ) from exc

            if not isinstance(data, dict):
                raise ValueError("Builder response JSON root must be an object")
            expected = safe_target_path(step.get("target_file"), root)
            path = safe_target_path(data.get("path"), root)
            if path != expected:
                raise ValueError(
                    f"Builder path mismatch: expected {expected!r}, received {path!r}"
                )
            content = data.get("content")
            if not isinstance(content, str):
                raise ValueError("Builder content must be a string")
            if path.endswith(".py"):
                try:
                    compile(content, path, "exec")
                except SyntaxError as exc:
                    location = (
                        f"line {exc.lineno}, column {exc.offset}"
                        if exc.lineno else "unknown location"
                    )
                    detail = exc.msg or "invalid Python syntax"
                    raise ValueError(
                        f"Builder generated invalid Python for {path}: "
                        f"{detail} ({location}). Return the complete corrected file."
                    ) from exc

            atomic_write_text(path, content, root)
            emit_event("builder_completed", state.get("task_id"), step_id=str(step.get("id")), attempt=attempt, target_file=path, response_chars=len(out))
            print(
                f"[builder] success attempt={attempt}/{max_attempts} "
                f"finish_reason={finish_reason} max_tokens={max_tokens} "
                f"response_chars={len(out)}"
            )
            return path

        except (BudgetExceeded, RuntimeBudgetExpired):
            raise
        except Exception as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            validation_feedback = safe_response_excerpt(last_error, 1200)
            if finish_reason != "unknown":
                previous_finish_reason = finish_reason
            retryable = builder_error_is_retryable(
                exc,
                finish_reason=finish_reason,
                invalid_json_response=invalid_json_response,
            )
            emit_event(
                "builder_attempt_failed", state.get("task_id"),
                step_id=str(step.get("id")), attempt=attempt,
                error=safe_response_excerpt(last_error, 700),
                retryable=retryable, finish_reason=finish_reason,
                max_tokens=max_tokens,
            )
            error_response = getattr(exc, "response", None)
            status = getattr(error_response, "status_code", getattr(raw, "status_code", None))
            print(
                f"[builder] attempt={attempt}/{max_attempts} failed "
                f"http_status={status if status is not None else 'unavailable'} "
                f"finish_reason={finish_reason} max_tokens={max_tokens} "
                f"retryable={retryable} error={safe_response_excerpt(last_error, 900)}"
            )
            headers = getattr(error_response, "headers", {}) if error_response is not None else {}
            if attempt >= max_attempts or not retryable:
                break
            delay = retry_delay_seconds(headers, attempt)
            print(
                f"[builder] retrying after {delay}s with max_tokens="
                f"{builder_output_token_limit(attempt + 1, previous_finish_reason)}"
            )
            time.sleep(delay)

    raise RuntimeError(
        f"Builder failed after {attempt} attempt(s): "
        f"{safe_response_excerpt(last_error, 1000)}"
    )

def enforce_target_files(allowed, before_snapshot=None, root=None):
    """Reject Builder writes outside the current planned deliverable set."""
    root = Path(root or WORKSPACE_ROOT).resolve()
    allowed_paths = {safe_target_path(path, root) for path in allowed}
    after_snapshot = PROJECT_WORKSPACE.local_snapshot()
    return validate_workspace_changes(before_snapshot or {}, after_snapshot, allowed_paths)

def emit_report(state):
    head_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    payload = build_report_payload(
        state,
        AGENT_ID,
        os.environ["GITHUB_REPOSITORY"],
        head_sha,
    )
    try:
        artifact_root = write_task_artifacts(state, payload, ".")
        emit_event("task_report_emitted", state.get("task_id"), status=state.get("status"), artifact_directory=str(artifact_root), report_id=payload.get("report_id"))
    except Exception as exc:
        # Artifact failures must not suppress the authoritative terminal report.
        payload["diagnostic_artifact_status"] = "failed"
        payload["diagnostic_artifact_error"] = safe_response_excerpt(exc, 300)
        emit_event("artifact_bundle_failed", state.get("task_id"), error=safe_response_excerpt(exc, 300))
    set_output("action", "report")
    set_multiline_output("report_payload", json.dumps(payload))


def checkpoint_for_continuation(state, reason, event_name):
    state["status"] = "in_progress"
    state["blocked_reason"] = None
    state.setdefault("history", []).append({"event": event_name, "reason": str(reason)[:500], "ts": now()})
    save_state(state)
    set_output("continue_payload", json.dumps(build_continuation_payload(state)))
    set_output("action", "continue")


def main():
    global _last_accounted_monotonic
    _last_accounted_monotonic = time.monotonic()
    max_run_seconds = parse_max_run_seconds(os.environ.get("MAX_RUN_SECONDS"))
    configure_deadline(max_run_seconds, reserve_seconds=300)
    run_deadline = time.monotonic() + max_run_seconds - 300
    state = load_state()

    if EVENT == "run_task":
        if not TASK or not TASK_ID:
            raise RuntimeError("run_task requires both task and task_id")
        if state:
            current_status = state.get("status")
            if state.get("task_id") == TASK_ID:
                if state.get("goal") != TASK:
                    raise RuntimeError("duplicate task_id received with a different task body")
                if current_status in ("completed", "blocked"):
                    print(f"ignoring duplicate run_task for terminal task {TASK_ID}")
                    set_output("action", "none")
                    return
                print(f"resuming duplicate delivery for task {TASK_ID}")
            elif current_status not in ("completed", "blocked"):
                current_time = datetime.datetime.now(datetime.timezone.utc)
                stale_hours = max(
                    (current_time - parse_time(state.get("last_updated"))).total_seconds() / 3600,
                    (current_time - parse_time(state.get("started_at"))).total_seconds() / 3600,
                )
                allowed_hours = float(state.get("max_total_hours", 12))
                if stale_hours <= allowed_hours:
                    raise RuntimeError(
                        f"refusing task {TASK_ID}: task {state.get('task_id')} is still {current_status} "
                        f"and is only {stale_hours:.1f} hours old"
                    )
                previous_task = {
                    "task_id": state.get("task_id"),
                    "goal": state.get("goal"),
                    "status": "blocked",
                    "blocked_reason": f"stale task superseded after {stale_hours:.1f} hours",
                }
                state = fresh_state(TASK, TASK_ID)
                state["recovered_from_stale_task"] = previous_task
                state["history"].append({"event": "stale_task_superseded", "task_id": previous_task["task_id"], "ts": now()})
                save_state(state)
            else:
                state = fresh_state(TASK, TASK_ID)
                save_state(state)
        else:
            state = fresh_state(TASK, TASK_ID)
            save_state(state)
    elif EVENT == "continue_loop":
        if not state or not state.get("goal"):
            raise RuntimeError("continue_loop received but no recoverable state.json exists")
        if not TASK_ID or TASK_ID != state.get("task_id"):
            raise RuntimeError("continue_loop task_id does not match persisted state")
        if state.get("status") in ("completed", "blocked"):
            emit_report(state)
            return
        last_updated = parse_time(state.get("last_updated"))
        age_hours = (datetime.datetime.now(datetime.timezone.utc) - last_updated).total_seconds() / 3600
        max_hours = float(state.get("max_total_hours", 12))
        if age_hours > max_hours:
            state["status"] = "blocked"
            state["blocked_reason"] = f"stale task state: last updated {age_hours:.1f} hours ago"
            save_state(state)
            emit_report(state)
            return
    elif EVENT == "resume_blocked":
        if not state:
            raise RuntimeError("resume_blocked received but no persisted state.json exists")
        if not TASK_ID or TASK_ID != state.get("task_id"):
            raise RuntimeError("resume_blocked task_id does not match persisted state")
        if state.get("status") != "blocked":
            raise RuntimeError("resume_blocked is only allowed for a blocked task")
        try:
            initialize_workspace(state, deadline=run_deadline)
        except RuntimeBudgetExpired as exc:
            checkpoint_for_continuation(state, exc, "workspace_restore_runtime_checkpoint")
            return
        except WorkspaceError as exc:
            state["status"] = "blocked"
            state["workspace_backend"] = "unavailable"
            state["blocked_reason"] = f"B2 workspace unavailable: {exc}"
            save_state(state)
            emit_report(state)
            return
        recovered = reconcile_blocked_state(
            state,
            lambda command: run_cmd(command, cwd=WORKSPACE_ROOT),
            file_exists=lambda value: (WORKSPACE_ROOT / value).is_file(),
            root=WORKSPACE_ROOT,
        )
        emit_event("blocked_state_reconciled", state.get("task_id"), verified_deliverables=recovered)
        print(f"[recovery] verified completed deliverables: {recovered}")
        save_state(state)
    else:
        raise RuntimeError(
            f"unsupported workflow event {EVENT!r}; use run_task, continue_loop, or resume_blocked"
        )

    try:
        initialize_workspace(state, deadline=run_deadline)
    except RuntimeBudgetExpired as exc:
        checkpoint_for_continuation(state, exc, "workspace_restore_runtime_checkpoint")
        return
    except WorkspaceError as exc:
        state["status"] = "blocked"
        state["workspace_backend"] = "unavailable"
        state["blocked_reason"] = f"B2 workspace unavailable: {exc}"
        save_state(state)
        emit_report(state)
        return

    if state["status"] in ("completed", "blocked"):
        emit_report(state)
        return

    if not state["steps"]:
        try:
            state["steps"] = planner(state, max_attempts=2, root=WORKSPACE_ROOT)
            state["status"] = "in_progress"
            state["blocked_reason"] = None
            save_state(state)
        except RuntimeBudgetExpired as exc:
            state["status"] = "in_progress"
            state.setdefault("history", []).append({"event": "planner_runtime_checkpoint", "reason": str(exc), "ts": now()})
            save_state(state)
            set_output("continue_payload", json.dumps(build_continuation_payload(state)))
            set_output("action", "continue")
            return
        except Exception as exc:
            state["status"] = "blocked"
            state["blocked_reason"] = f"Planner failed: {safe_response_excerpt(exc, 500)}"
            state.setdefault("history", []).append({
                "event": "planner_failed",
                "ts": now(),
                "reason": state["blocked_reason"],
            })
            save_state(state)
            emit_report(state)
            return

    steps_this_run = 0

    state["steps"] = order_steps(state["steps"])
    for step in state["steps"]:
        if step["done"]:
            continue
        dependencies = step.get("depends_on", [])
        if not all(
            next((candidate.get("done", False) for candidate in state["steps"]
                  if str(candidate.get("id")) == str(dependency)), False)
            for dependency in dependencies
        ):
            print(f"[dependency] waiting for prerequisites of step {step.get('id')}")
            continue
        if steps_this_run >= state.get("max_steps_per_run", 40):
            break
        if time.monotonic() >= run_deadline:
            state.setdefault("history", []).append({"event": "run_wallclock_checkpoint", "steps_this_run": steps_this_run, "ts": now()})
            save_state(state)
            break
        uncheckpointed_runtime = (
            max(0.0, time.monotonic() - _last_accounted_monotonic)
            if _last_accounted_monotonic is not None else 0.0
        )
        if task_runtime_exceeded(state, uncheckpointed_runtime):
            state["status"] = "blocked"
            state["blocked_reason"] = "max_total_hours exceeded"
            save_state(state)
            break
        used = state["token_usage"]["input"] + state["token_usage"]["output"]
        if used >= state.get("token_budget", 3000000):
            state["status"] = "blocked"
            state["blocked_reason"] = "token_budget exceeded"
            save_state(state)
            break

        while step["attempts"] < state.get("max_step_retries", 3):
            if state.get("total_steps_executed", 0) >= state.get("max_total_steps", 120):
                state["status"] = "blocked"
                state["blocked_reason"] = "max_total_steps exceeded"
                save_state(state)
                break
            if steps_this_run >= state.get("max_steps_per_run", 40) or time.monotonic() >= run_deadline:
                if step.get("status") == "running":
                    step["status"] = "pending"
                    step["last_error"] = "run deadline reached before attempt started"
                    save_state(state)
                break
            step["attempts"] += 1
            step["status"] = "running"
            step["attempt_started_at"] = now()
            step.setdefault("started_at", step["attempt_started_at"])
            emit_event("step_started", state.get("task_id"), step_id=str(step.get("id")), attempt=step["attempts"], target_file=step.get("target_file"), plan_version=state.get("plan_version"))
            state["total_steps_executed"] = state.get("total_steps_executed", 0) + 1
            steps_this_run += 1
            save_state(state)
            try:
                workspace_before = PROJECT_WORKSPACE.local_snapshot()
                path = builder(state, step, root=WORKSPACE_ROOT)
                enforce_target_files(
                    {s["target_file"] for s in state["steps"]},
                    before_snapshot=workspace_before,
                    root=WORKSPACE_ROOT,
                )
                workspace_metrics = PROJECT_WORKSPACE.publish(deadline=run_deadline)
                emit_event("project_workspace_published", state.get("task_id"), project_id=state.get("project_id"), files=workspace_metrics["files"], bytes=workspace_metrics["bytes"], cleanup_failures=workspace_metrics["cleanup_failures"])
                published_snapshot = PROJECT_WORKSPACE.local_snapshot()
                rc, out = verify_with_dependency_recovery(
                    state, step, WORKSPACE_ROOT, deadline=run_deadline
                )
                verification_changes = enforce_target_files(
                    {s["target_file"] for s in state["steps"]},
                    before_snapshot=published_snapshot,
                    root=WORKSPACE_ROOT,
                )
                if verification_changes:
                    verification_metrics = PROJECT_WORKSPACE.publish(deadline=run_deadline)
                    emit_event("project_workspace_updated_after_verification", state.get("task_id"), project_id=state.get("project_id"), files=verification_metrics["files"], bytes=verification_metrics["bytes"])
                elapsed = max(0.0, (parse_time(now()) - parse_time(step["attempt_started_at"])).total_seconds())
                step["duration_seconds"] = round(float(step.get("duration_seconds", 0) or 0) + elapsed, 3)
                step["attempt_completed_at"] = now()
                step["verification"] = {"exit_code": rc, "passed": rc == 0, "output_excerpt": safe_response_excerpt(out, 500)}
                if rc == 0:
                    step["done"] = True
                    step["status"] = "completed"
                    step["completed_at"] = now()
                    step["last_error"] = None
                    state["history"].append({"step": step["id"], "event": "done", "duration_seconds": elapsed, "attempt": step["attempts"], "ts": now()})
                    emit_event("step_completed", state.get("task_id"), step_id=str(step.get("id")), attempt=step["attempts"], duration_seconds=elapsed, verification_exit_code=rc)
                    save_state(state)
                    break
                step["status"] = "retrying"
                step["last_error"] = out[-1500:]
                emit_event("step_verification_failed", state.get("task_id"), step_id=str(step.get("id")), attempt=step["attempts"], duration_seconds=elapsed, verification_exit_code=rc, error=safe_response_excerpt(step["last_error"], 500))
            except RuntimeBudgetExpired as exc:
                step["status"] = "pending"
                step["last_error"] = str(exc)
                step["attempt_completed_at"] = now()
                state.setdefault("history", []).append({"event": "step_runtime_checkpoint", "step_id": step.get("id"), "ts": now()})
                save_state(state)
                break
            except WorkspaceError as exc:
                step["status"] = "blocked"
                step["attempt_completed_at"] = now()
                state["status"] = "blocked"
                state["blocked_reason"] = f"project workspace error: {exc}"
                emit_event("project_workspace_failed", state.get("task_id"), error=safe_response_excerpt(exc, 500))
                save_state(state)
                break
            except BudgetExceeded as exc:
                step["status"] = "blocked"
                step["attempt_completed_at"] = now()
                state["status"] = "blocked"
                state["blocked_reason"] = str(exc)
                emit_event("step_blocked_by_budget", state.get("task_id"), step_id=str(step.get("id")), attempt=step.get("attempts"), error=safe_response_excerpt(exc, 500))
                save_state(state)
                break
            except Exception as e:
                elapsed = max(0.0, (parse_time(now()) - parse_time(step["attempt_started_at"])).total_seconds()) if step.get("attempt_started_at") else 0.0
                step["duration_seconds"] = round(float(step.get("duration_seconds", 0) or 0) + elapsed, 3)
                step["attempt_completed_at"] = now()
                step["status"] = "retrying"
                step["last_error"] = safe_response_excerpt(e, 1500)
                emit_event("step_execution_failed", state.get("task_id"), step_id=str(step.get("id")), attempt=step.get("attempts"), duration_seconds=elapsed, error=step["last_error"][:500])
            save_state(state)
        else:
            step["status"] = "failed"
            emit_event("step_retries_exhausted", state.get("task_id"), step_id=str(step.get("id")), attempts=step.get("attempts"), error=safe_response_excerpt(step.get("last_error"), 500))
            trigger = replan_trigger(state)
            if trigger:
                try:
                    state["replan_context"] = trigger
                    revised_steps = planner(state, max_attempts=2, root=WORKSPACE_ROOT)
                    apply_replanned_plan(state, revised_steps, trigger)
                    state.pop("replan_context", None)
                    save_state(state)
                    emit_event("replan_accepted", state.get("task_id"), plan_version=state.get("plan_version"), trigger=trigger.get("kind"), steps=len(state.get("steps", [])))
                    print(f"[replanner] accepted plan_version={state['plan_version']} trigger={trigger['kind']}")
                except BudgetExceeded as exc:
                    state["status"] = "blocked"
                    state["blocked_reason"] = str(exc)
                    save_state(state)
                    break
                except RuntimeBudgetExpired as exc:
                    state["status"] = "in_progress"
                    state.setdefault("history", []).append({"event": "replanner_runtime_checkpoint", "reason": str(exc), "ts": now()})
                    save_state(state)
                    break
                except Exception as exc:
                    state["status"] = "blocked"
                    state["blocked_reason"] = f"Re-planner failed: {safe_response_excerpt(exc, 400)}"
                    state.setdefault("history", []).append({
                        "event": "replan_failed", "trigger": trigger, "reason": state["blocked_reason"], "ts": now()
                    })
                    state.pop("replan_context", None)
                    save_state(state)
                    break
                # The revised plan is checkpointed; execute it in the next bounded relay.
                break
            state["status"] = "blocked"
            state["blocked_reason"] = f"step {step['id']} failed: {step.get('last_error','')[:200]}"
            save_state(state)
            break
        if state["status"] == "blocked":
            break

    if state["status"] == "in_progress" and time.monotonic() >= run_deadline:
        if not state.get("history") or state["history"][-1].get("event") != "run_wallclock_checkpoint":
            state.setdefault("history", []).append({
                "event": "run_wallclock_checkpoint",
                "steps_this_run": steps_this_run,
                "ts": now(),
            })
            save_state(state)

    if state["status"] == "in_progress" and all(s["done"] for s in state["steps"]) and time.monotonic() < run_deadline:
        fails = []
        for cmd in done_commands():
            neg = cmd.startswith("!")
            c = cmd[1:].strip() if neg else cmd
            rc, out = run_cmd(c, cwd=Path.cwd())
            if (neg and rc == 0) or (not neg and rc != 0):
                fails.append(f"{cmd}: {out[-300:]}")
        if fails:
            state["status"] = "blocked"
            state["blocked_reason"] = "; ".join(fails)[:500]
        else:
            coherence = check_coherence(state, WORKSPACE_ROOT)
            state["coherence_report"] = coherence
            emit_event("coherence_check_completed", state.get("task_id"), passed=coherence.get("passed"), errors=coherence.get("summary", {}).get("errors"), warnings=coherence.get("summary", {}).get("warnings"))
            state.setdefault("history", []).append({
                "event": "coherence_check",
                "passed": coherence["passed"],
                "errors": coherence["summary"]["errors"],
                "warnings": coherence["summary"]["warnings"],
                "finding_codes": sorted({item["code"] for item in coherence["findings"]}),
                "ts": now(),
            })
            if not coherence["passed"]:
                trigger = replan_trigger(state)
                if trigger:
                    try:
                        state["replan_context"] = trigger
                        revised_steps = planner(state, max_attempts=2)
                        apply_replanned_plan(state, revised_steps, trigger)
                        state.pop("replan_context", None)
                    except BudgetExceeded as exc:
                        state["status"] = "blocked"
                        state["blocked_reason"] = str(exc)
                    except RuntimeBudgetExpired as exc:
                        state["status"] = "in_progress"
                        state.setdefault("history", []).append({"event": "replanner_runtime_checkpoint", "reason": str(exc), "ts": now()})
                    except Exception as exc:
                        state["status"] = "blocked"
                        state["blocked_reason"] = f"Re-planner failed: {safe_response_excerpt(exc, 400)}"
                        state.setdefault("history", []).append({
                            "event": "replan_failed", "trigger": trigger,
                            "reason": state["blocked_reason"], "ts": now()
                        })
                        state.pop("replan_context", None)
                else:
                    codes = sorted({item["code"] for item in coherence["findings"] if item["severity"] == "error"})
                    state["status"] = "blocked"
                    state["blocked_reason"] = (
                        "Coherence check failed: " + ", ".join(codes[:12])
                    )[:500]
            else:
                verification = run_verification(
                    WORKSPACE_ROOT, deadline=run_deadline,
                    base_env=verification_environment(WORKSPACE_ROOT),
                )
                state["verification_report"] = verification
                emit_event("e2e_verification_completed", state.get("task_id"), status=verification.get("status"), results=len(verification.get("results", [])))
                state.setdefault("history", []).append({
                    "event": "e2e_verification",
                    "status": verification.get("status"),
                    "result_count": len(verification.get("results", [])),
                    "ts": now(),
                })
                if verification.get("status") == "deferred":
                    state["status"] = "in_progress"
                    state.setdefault("history", []).append({"event": "e2e_verification_deferred", "reason": verification.get("reason"), "ts": now()})
                elif verification.get("status") == "failed":
                    failures = [
                        result for result in verification.get("results", [])
                        if result.get("status") == "failed"
                    ]
                    details = "; ".join(
                        f"{item.get('name', 'verification')}: " +
                        ", ".join(item.get("failures", []))
                        for item in failures
                    )
                    state["status"] = "blocked"
                    state["blocked_reason"] = (
                        "E2E verification failed: " + details
                    )[:1000]
                else:
                    state["status"] = "completed"
        save_state(state)

    if state["status"] in ("completed", "blocked"):
        emit_report(state)
    else:
        state["relay_count"] = state.get("relay_count", 0) + 1
        if state["relay_count"] > state.get("max_relays", 20):
            state["status"] = "blocked"
            state["blocked_reason"] = "max_relays exceeded"
            save_state(state)
            emit_report(state)
        else:
            save_state(state)
            set_output("continue_payload", json.dumps(build_continuation_payload(state)))
            set_output("action", "continue")

if __name__ == "__main__":
    main()

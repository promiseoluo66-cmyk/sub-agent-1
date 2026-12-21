"""Per-task LLM call and token budget enforcement."""

class BudgetExceeded(RuntimeError):
    """Raised before a provider request when its task budget is exhausted."""


def estimate_message_tokens(messages):
    """Conservatively estimate prompt tokens from serialized message content."""
    import json
    serialized = json.dumps(messages, ensure_ascii=False, separators=(",", ":"))
    return max(1, (len(serialized) + 2) // 3)


def prepare_llm_call(state, messages, requested_output_tokens):
    """Count a request before network I/O and reserve its estimated token ceiling."""
    calls_limit = int(state.get("max_llm_calls", 60))
    tokens_limit = int(state.get("token_budget", 3000000))
    calls_used = int(state.get("llm_calls_used", 0))
    usage = state.setdefault("token_usage", {"input": 0, "output": 0})
    reserved = int(state.get("reserved_tokens", 0))
    actual = int(usage.get("input", 0)) + int(usage.get("output", 0))

    if calls_limit < 1 or calls_used >= calls_limit:
        raise BudgetExceeded("max_llm_calls exceeded")
    prompt_estimate = estimate_message_tokens(messages)
    remaining = tokens_limit - actual - reserved
    output_ceiling = min(int(requested_output_tokens), remaining - prompt_estimate)
    if output_ceiling < 1:
        raise BudgetExceeded("max_tokens budget exhausted before provider request")

    reservation = prompt_estimate + output_ceiling
    state["llm_calls_used"] = calls_used + 1
    state["reserved_tokens"] = reserved + reservation
    return output_ceiling, reservation


def build_continuation_payload(state):
    """Preserve the original task-wide limits across repository_dispatch relays."""
    return {
        "task_id": state["task_id"],
        "project_id": state.get("project_id"),
        "ref": "main",
        "max_tokens": str(int(state.get("token_budget", 3000000))),
        "max_llm_calls": str(int(state.get("max_llm_calls", 60))),
    }


def settle_llm_call(state, reservation, provider_usage):
    """Replace a request reservation with provider-reported token usage."""
    if provider_usage is None:
        state["usage_unavailable"] = True
        return
    prompt = getattr(provider_usage, "prompt_tokens", None)
    completion = getattr(provider_usage, "completion_tokens", None)
    if not isinstance(prompt, int) or not isinstance(completion, int):
        state["usage_unavailable"] = True
        return
    state["reserved_tokens"] = max(0, int(state.get("reserved_tokens", 0)) - reservation)
    usage = state.setdefault("token_usage", {"input": 0, "output": 0})
    usage["input"] = int(usage.get("input", 0)) + prompt
    usage["output"] = int(usage.get("output", 0)) + completion
    state["usage_unavailable"] = False

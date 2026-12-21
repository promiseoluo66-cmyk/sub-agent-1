"""Execution primitives: bounded provider retries and isolated verification commands."""
import datetime
import email.utils
import os
import shlex
import signal
import subprocess
import time


def retry_delay_seconds(headers, attempt, maximum=60):
    """Honor provider Retry-After hints, otherwise use capped exponential backoff."""
    normalized = {str(k).lower(): str(v).strip() for k, v in (headers or {}).items()}
    delay = None
    retry_ms = normalized.get("retry-after-ms")
    retry_after = normalized.get("retry-after")
    if retry_ms:
        try:
            delay = float(retry_ms) / 1000.0
        except (TypeError, ValueError):
            delay = None
    if delay is None and retry_after:
        try:
            delay = float(retry_after)
        except (TypeError, ValueError):
            try:
                parsed = email.utils.parsedate_to_datetime(retry_after)
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=datetime.timezone.utc)
                delay = (parsed - datetime.datetime.now(datetime.timezone.utc)).total_seconds()
            except (TypeError, ValueError, OverflowError):
                delay = None
    if delay is None:
        delay = min(2 ** max(0, int(attempt) - 1), 30)
    return max(0.0, min(float(maximum), delay))


def retryable_provider_error(error):
    """Retry transient HTTP failures and transport-level failures only."""
    name = type(error).__name__
    if name in {"APIConnectionError", "APITimeoutError", "TimeoutError", "ConnectionError"}:
        return True
    response = getattr(error, "response", None)
    status = getattr(response, "status_code", None)
    return status in (408, 409, 429) or (isinstance(status, int) and status >= 500)


def _safe_environment():
    blocked_fragments = ("TOKEN", "SECRET", "PASSWORD", "CREDENTIAL", "API_KEY", "PRIVATE_KEY")
    allowed = {}
    for key, value in os.environ.items():
        upper = key.upper()
        if upper in {"GH_PAT", "LLM_API_KEY", "GITHUB_TOKEN", "ACTIONS_RUNTIME_TOKEN"} or upper.startswith(("R2_", "AWS_", "CLOUDFLARE_")):
            continue
        if any(fragment in upper for fragment in blocked_fragments):
            continue
        allowed[key] = value
    return allowed


def run_isolated_command(command, timeout, cwd=None, max_output_chars=5000, env=None):
    """Execute argv without a shell, strip credentials, and kill the full process group."""
    if not isinstance(command, str) or not command.strip():
        raise ValueError("verification command must be a non-empty string")
    argv = shlex.split(command, posix=(os.name != "nt"))
    if not argv:
        raise ValueError("verification command resolved to an empty argument list")
    shell_operators = {";", "&&", "||", "|", ">", ">>", "<", "<<", "&"}
    if any(part in shell_operators for part in argv):
        raise ValueError("shell operators are not permitted in verification commands; use a single executable")
    if os.name == "nt":
        process = subprocess.Popen(
            argv, cwd=cwd, env=(dict(env) if env is not None else _safe_environment()), stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
        )
    else:
        process = subprocess.Popen(
            argv, cwd=cwd, env=(dict(env) if env is not None else _safe_environment()), stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, start_new_session=True,
        )
    try:
        stdout, stderr = process.communicate(timeout=max(1, int(timeout)))
    except subprocess.TimeoutExpired:
        if os.name == "nt":
            process.kill()
        else:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        stdout, stderr = process.communicate()
        detail = (stdout or "") + (stderr or "")
        return 124, (detail + "\nverification timed out after " + str(timeout) + "s")[-max_output_chars:]
    output = (stdout or "") + (stderr or "")
    return process.returncode, output[-max_output_chars:]

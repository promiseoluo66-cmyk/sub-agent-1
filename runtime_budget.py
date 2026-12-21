"""Monotonic per-run deadline with reserved time for checkpoint/report finalization."""
import time

_deadline = None
_reserve = 0


class RuntimeBudgetExpired(TimeoutError):
    """Raised before starting work that cannot fit inside the run budget."""


def configure_deadline(max_run_seconds, reserve_seconds=300):
    global _deadline, _reserve
    if isinstance(max_run_seconds, bool) or not isinstance(max_run_seconds, (int, float)) or max_run_seconds <= 0:
        raise ValueError("max_run_seconds must be positive")
    if isinstance(reserve_seconds, bool) or not isinstance(reserve_seconds, (int, float)) or reserve_seconds < 0 or reserve_seconds >= max_run_seconds:
        raise ValueError("reserve_seconds must be non-negative and less than max_run_seconds")
    _reserve = float(reserve_seconds)
    _deadline = time.monotonic() + float(max_run_seconds) - _reserve
    return _deadline


def deadline():
    return _deadline


def remaining_seconds():
    if _deadline is None:
        return None
    return max(0.0, _deadline - time.monotonic())


def remaining_timeout(cap_seconds):
    remaining = remaining_seconds()
    if remaining is None:
        return float(cap_seconds)
    if remaining <= 0:
        raise RuntimeBudgetExpired("worker runtime deadline reached; checkpoint and resume in the next run")
    return max(0.1, min(float(cap_seconds), remaining))

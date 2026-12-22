"""Safe parsing and atomic writing of complete Builder file responses."""
import json
from pathlib import Path
from worker_safety import atomic_write_text, validate_relative_target

class BuilderOutputTooLarge(RuntimeError):
    """Builder exhausted its one retry without producing a complete file."""

def write_builder_response(response_text, finish_reason, target_file, root):
    """Validate a complete JSON file response before atomically writing it."""
    if finish_reason == "length":
        raise BuilderOutputTooLarge("blocked: output_too_large (truncated response)")
    if not isinstance(response_text, str) or not response_text.strip():
        raise ValueError("Builder returned empty content")
    if len(response_text) > 100000:
        raise ValueError("Builder JSON response exceeded 100000 characters")
    text = response_text.strip()
    fence = chr(96) * 3
    if text.startswith(fence):
        lines = text.splitlines()
        if lines and lines[0].lstrip().startswith(fence):
            lines = lines[1:]
        text = "\n".join(lines).strip()
        if text.endswith(fence):
            text = text[:-3].rstrip()
    start = text.find("{")
    if start < 0:
        raise ValueError("Builder response did not contain a JSON object")
    data, end = json.JSONDecoder().raw_decode(text, start)
    if not isinstance(data, dict):
        raise ValueError("Builder response JSON root must be an object")
    if text[end:].strip():
        raise ValueError("Builder response contained trailing data after JSON")
    expected = validate_relative_target(target_file, root)
    received = validate_relative_target(data.get("path"), root)
    if received != expected:
        raise ValueError(f"Builder path mismatch: expected {expected!r}, received {received!r}")
    content = data.get("content")
    if not isinstance(content, str):
        raise ValueError("Builder content must be a string")
    if received.endswith(".py"):
        compile(content, received, "exec")
    return atomic_write_text(received, content, Path(root))

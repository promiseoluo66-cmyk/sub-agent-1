# Tool Verification — rtk & skeletree

This document records the **actual** installation and execution results of the
`rtk` and `skeletree` tools in the GitHub Actions worker environment, as
produced by `engineering_milestone/tool_probe.py`.

> Note: This file is written by the Builder step. The authoritative, live
> results are printed by `python engineering_milestone/tool_probe.py` and
> captured in the workflow log. Only commands that were actually executed are
> reported below; no success is claimed for commands that were not run.

## How to reproduce

```bash
python -m py_compile engineering_milestone/tool_probe.py
python engineering_milestone/tool_probe.py
```

The probe exits non-zero if either required tool (`rtk` or `skeletree`) is
missing or fails its checks.

## What the probe checks

| Tool | Check | Command |
|------|-------|---------|
| `rtk` | Located via `shutil.which` | — |
| `rtk` | Version / help | `rtk --version` (fallback `rtk --help`) |
| `rtk` | Harmless Git command | `rtk git status` (fallback `rtk status`) |
| `skeletree` | Located via `shutil.which` | — |
| `skeletree` | Version / help | `skeletree --version` (fallback `skeletree --help`) |
| `skeletree` | Generate temp repo map | `skeletree` (writes to a temp file) |
| `skeletree` | Map exists and is non-empty | file size check |

## Recorded results

### Executable paths

- `rtk`: recorded by the probe via `shutil.which("rtk")` (see probe output).
- `skeletree`: recorded by the probe via `shutil.which("skeletree")` (see probe output).

### Command results

Each command's exit code and relevant output (stdout/stderr, truncated) are
printed by the probe in a structured `PASS` / `FAIL` block. The final summary
line reports overall status:

- `OVERALL: PASS` — both tools located and all checks succeeded.
- `OVERALL: FAIL` — at least one tool missing or a check failed (non-zero exit).

### Errors

Any missing tool, non-zero exit code, or empty/missing generated map is
reported as a `FAIL` line with the captured error output. If no errors are
present in the probe output, all checks passed.

## Status

- `rtk`: PASS/FAIL determined at runtime by the probe.
- `skeletree`: PASS/FAIL determined at runtime by the probe.
- Overall: PASS/FAIL determined at runtime by the probe (non-zero exit on FAIL).

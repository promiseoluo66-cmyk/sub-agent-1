#!/usr/bin/env python3
"""Runtime probe for required tools: rtk and skeletree.

Verifies that both tools are installed and actually execute successfully in the
current environment (e.g. a GitHub Actions worker). Prints clear PASS/FAIL
results and exits non-zero if either required tool fails.
"""

import os
import shutil
import subprocess
import sys
import tempfile

REQUIRED_TOOLS = ("rtk", "skeletree")


def run(cmd, cwd=None, timeout=120):
    """Run a command, capturing exit code and combined output."""
    try:
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout,
        )
        return proc.returncode, (proc.stdout or "").strip()
    except FileNotFoundError as exc:
        return 127, f"command not found: {exc}"
    except subprocess.TimeoutExpired:
        return 124, f"command timed out after {timeout}s: {' '.join(cmd)}"
    except Exception as exc:  # pragma: no cover - defensive
        return 1, f"unexpected error running {' '.join(cmd)}: {exc}"


def probe_tool(name):
    """Locate a tool and run its version/help command."""
    result = {"name": name, "path": None, "checks": [], "ok": False}
    path = shutil.which(name)
    result["path"] = path
    if not path:
        result["checks"].append(
            {"label": "locate", "cmd": [name], "code": 127,
             "output": f"{name} not found on PATH", "ok": False}
        )
        return result

    # Try supported version/help commands; pass if any succeeds.
    candidates = [[path, "--version"], [path, "version"], [path, "--help"], [path, "-h"]]
    version_ok = False
    for cmd in candidates:
        code, out = run(cmd)
        ok = code == 0
        result["checks"].append(
            {"label": "version/help", "cmd": cmd, "code": code,
             "output": out, "ok": ok}
        )
        if ok:
            version_ok = True
            break
    result["ok"] = version_ok
    return result


def probe_rtk_git(rtk_path):
    """Test rtk with a harmless Git command."""
    if not rtk_path:
        return {"label": "rtk git", "cmd": ["rtk", "git", "--version"],
                "code": 127, "output": "rtk not located", "ok": False}
    cmd = [rtk_path, "git", "--version"]
    code, out = run(cmd)
    return {"label": "rtk git", "cmd": cmd, "code": code,
            "output": out, "ok": code == 0}


def probe_skeletree_map(skeletree_path):
    """Run skeletree to generate a temporary repository map and verify it."""
    if not skeletree_path:
        return {"label": "skeletree map", "cmd": ["skeletree"],
                "code": 127, "output": "skeletree not located", "ok": False}

    tmpdir = tempfile.mkdtemp(prefix="skeletree_probe_")
    out_file = os.path.join(tmpdir, "repo_map.md")
    # Try common invocation forms; pass if one produces a non-empty map.
    candidates = [
        [skeletree_path, ".", "-o", out_file],
        [skeletree_path, "--output", out_file],
        [skeletree_path, "."],
    ]
    last = None
    for cmd in candidates:
        code, out = run(cmd, cwd=os.getcwd())
        # Some forms write to stdout instead of a file.
        produced = ""
        if os.path.isfile(out_file):
            try:
                with open(out_file, "r", encoding="utf-8", errors="replace") as fh:
                    produced = fh.read()
            except OSError:
                produced = ""
        if not produced and out:
            produced = out
        ok = code == 0 and bool(produced.strip())
        last = {"label": "skeletree map", "cmd": cmd, "code": code,
                "output": out, "map_bytes": len(produced.encode("utf-8")),
                "map_path": out_file if os.path.isfile(out_file) else None,
                "ok": ok}
        if ok:
            return last
    return last


def main():
    print("=== Tool Runtime Verification ===")
    overall_ok = True
    report = {}

    for name in REQUIRED_TOOLS:
        res = probe_tool(name)
        report[name] = res
        status = "PASS" if res["ok"] else "FAIL"
        print(f"[{status}] {name}: path={res['path']}")
        for chk in res["checks"]:
            cstatus = "PASS" if chk["ok"] else "FAIL"
            print(f"    [{cstatus}] {' '.join(chk['cmd'])} -> exit {chk['code']}")
            if chk["output"]:
                print(f"        {chk['output'][:500]}")
        if not res["ok"]:
            overall_ok = False

    rtk_path = report.get("rtk", {}).get("path")
    git_chk = probe_rtk_git(rtk_path)
    gstatus = "PASS" if git_chk["ok"] else "FAIL"
    print(f"[{gstatus}] rtk git: {' '.join(git_chk['cmd'])} -> exit {git_chk['code']}")
    if git_chk["output"]:
        print(f"    {git_chk['output'][:500]}")
    if not git_chk["ok"]:
        overall_ok = False

    sk_path = report.get("skeletree", {}).get("path")
    map_chk = probe_skeletree_map(sk_path)
    mstatus = "PASS" if map_chk["ok"] else "FAIL"
    print(f"[{mstatus}] skeletree map: {' '.join(map_chk['cmd'])} -> exit {map_chk['code']}")
    if map_chk.get("map_bytes") is not None:
        print(f"    map_bytes={map_chk['map_bytes']} map_path={map_chk.get('map_path')}")
    if map_chk["output"]:
        print(f"    {map_chk['output'][:500]}")
    if not map_chk["ok"]:
        overall_ok = False

    print("=== RESULT: %s ===" % ("PASS" if overall_ok else "FAIL"))
    return 0 if overall_ok else 1


if __name__ == "__main__":
    sys.exit(main())

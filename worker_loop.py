#!/usr/bin/env python3
import os, json, subprocess, shutil, uuid, datetime, sys
from openai import OpenAI

LLM_API_KEY = os.environ["LLM_API_KEY"]
LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "https://wekoya-api.wekoya.tech/v1")
LLM_MODEL = os.environ.get("LLM_MODEL", "deepseek-v4.1-flash")
GH_PAT = os.environ["GH_PAT"]
OWNER = os.environ["REPO_OWNER"]
REPO_NAME = os.environ["GITHUB_REPOSITORY"].split("/")[-1]
AGENT_ID = REPO_NAME.replace("sub-agent-", "")
TASK = os.environ.get("TASK", "").strip()
EVENT = os.environ.get("EVENT", "run_task")
STATE_PATH = "state.json"

client = OpenAI(api_key=LLM_API_KEY, base_url=LLM_BASE_URL)

PLANNER_SYSTEM = """You are the Planner. Emit 1-5 steps. Each step must produce at least one complete verifiable file.
Each step must have a shell `verify` command that exits 0 on success.
Use the repo map to understand existing symbols; do not re-plan work already done.
If done.md has a done_commands block, map those checks into the final steps.
Output ONLY JSON: {"steps":[{"id":1,"title":"...","target_file":"...","verify":"..."}]}
Rules: 1-5 steps. Never more. Never one-line steps. No prose. JSON only."""

BUILDER_SYSTEM = """You are the Builder. Produce the file for the current step.
Output ONLY JSON: {"path":"...","content":"...","done":true}
`content` is the complete file contents. No markdown fences, no prose.
If `last_error` is present, fix that error. Do not restate the whole task.
Only create/modify the current step's target file."""

def now():
    return datetime.datetime.utcnow().isoformat() + "Z"

def set_output(key, value):
    with open(os.environ["GITHUB_OUTPUT"], "a") as f:
        f.write(f"{key}={value}\n")

def set_multiline_output(key, value):
    with open(os.environ["GITHUB_OUTPUT"], "a") as f:
        f.write(f"{key}<<EOF\n{value}\nEOF\n")

def load_state():
    if os.path.exists(STATE_PATH):
        with open(STATE_PATH) as f:
            return json.load(f)
    return None

def save_state(state):
    state["last_updated"] = now()
    state["history"] = state.get("history", [])[-30:]
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f, indent=2)
    os.replace(tmp, STATE_PATH)

def fresh_state(task):
    return {
        "task_id": str(uuid.uuid4()),
        "goal": task,
        "status": "pending",
        "steps": [],
        "max_step_retries": 3,
        "relay_count": 0,
        "max_relays": 20,
        "max_total_hours": 12,
        "max_steps_per_run": 40,
        "max_total_steps": 120,
        "token_budget": 3000000,
        "started_at": now(),
        "last_updated": now(),
        "blocked_reason": None,
        "history": [],
        "token_usage": {"input": 0, "output": 0},
    }

def add_usage(state, usage):
    if usage is None:
        return
    state.setdefault("token_usage", {"input": 0, "output": 0})
    state["token_usage"]["input"] += usage.prompt_tokens or 0
    state["token_usage"]["output"] += usage.completion_tokens or 0

def call_llm(system, user, max_tokens, thinking=False, json_mode=True):
    kwargs = dict(
        model=LLM_MODEL,
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        max_tokens=max_tokens,
        temperature=0.2,
    )
    if json_mode:
        kwargs["response_format"] = {"type": "json_object"}
    kwargs["extra_body"] = {"thinking": {"type": "enabled" if thinking else "disabled"}}
    try:
        r = client.chat.completions.create(**kwargs)
    except Exception:
        kwargs.pop("extra_body", None)
        try:
            r = client.chat.completions.create(**kwargs)
        except Exception:
            kwargs.pop("response_format", None)
            r = client.chat.completions.create(**kwargs)
    return r.choices[0].message.content, r.usage

def run_cmd(cmd, timeout=300):
    if shutil.which("rtk") and not cmd.startswith("rtk "):
        cmd = "rtk " + cmd
    p = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
    return p.returncode, (p.stdout or "") + (p.stderr or "")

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

def build_builder_context(state, step):
    return json.dumps({
        "goal": state["goal"],
        "repo_map": repo_map(),
        "created_files": [s.get("target_file") for s in state["steps"] if s["done"]],
        "step": step["title"],
        "target_file": step.get("target_file"),
        "verify": step.get("verify"),
        "last_error": step.get("last_error"),
    })

def planner(state):
    prompt = json.dumps({"goal": state["goal"], "repo_map": repo_map(), "done_md": load_done_md()})
    out, usage = call_llm(PLANNER_SYSTEM, prompt, max_tokens=1024, thinking=True, json_mode=True)
    data = json.loads(out)
    steps = data["steps"][:5]
    for s in steps:
        s.setdefault("attempts", 0)
        s.setdefault("done", False)
        s.setdefault("last_error", None)
    return steps, usage

def builder(state, step):
    out, usage = call_llm(BUILDER_SYSTEM, build_builder_context(state, step), max_tokens=4096, thinking=False, json_mode=True)
    data = json.loads(out)
    path, content = data["path"], data["content"]
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w") as f:
        f.write(content)
    return path, usage

def enforce_target_files(allowed):
    p = subprocess.run(["git", "status", "--porcelain"], capture_output=True, text=True)
    for line in p.stdout.splitlines():
        if len(line) < 4:
            continue
        path = line[3:].strip()
        if " -> " in path:
            path = path.split(" -> ")[-1].strip()
        if path in allowed or path in {"state.json", "repo_map.md", "done.md"}:
            continue
        subprocess.run(["git", "checkout", "--", path], check=False)
        tracked = subprocess.run(["git", "ls-files", "--error-unmatch", path], capture_output=True)
        if os.path.exists(path) and tracked.returncode != 0:
            try:
                os.remove(path)
            except OSError:
                pass

def emit_report(state):
    set_output("action", "report")
    set_multiline_output("report_payload", json.dumps({
        "agent_id": AGENT_ID,
        "status": state["status"],
        "steps_done": sum(1 for s in state["steps"] if s["done"]),
        "steps_total": len(state["steps"]),
        "summary": state.get("blocked_reason") or ("all done" if state["status"] == "completed" else "finished"),
        "errors": [state.get("blocked_reason")] if state.get("blocked_reason") else [],
        "head_sha": os.environ.get("GITHUB_SHA", ""),
        "report_url": f"https://github.com/{os.environ['GITHUB_REPOSITORY']}",
    }))

def main():
    state = load_state()

    if EVENT == "run_task" and TASK:
        state = fresh_state(TASK)
        save_state(state)
    elif state is None or not state.get("goal"):
        if not TASK:
            print("no TASK and no valid state.json", file=sys.stderr)
            sys.exit(1)
        state = fresh_state(TASK)
        save_state(state)

    if state["status"] in ("completed", "blocked"):
        emit_report(state)
        return

    if not state["steps"]:
        steps, usage = planner(state)
        add_usage(state, usage)
        state["steps"] = steps
        state["status"] = "in_progress"
        save_state(state)

    started = datetime.datetime.fromisoformat(state["started_at"].rstrip("Z"))
    max_hours = state.get("max_total_hours", 12)
    steps_this_run = 0

    for step in state["steps"]:
        if step["done"]:
            continue
        if steps_this_run >= state.get("max_steps_per_run", 40):
            break
        if (datetime.datetime.utcnow() - started).total_seconds() / 3600 > max_hours:
            state["status"] = "blocked"
            state["blocked_reason"] = "max_total_hours exceeded"
            break
        used = state["token_usage"]["input"] + state["token_usage"]["output"]
        if used > state.get("token_budget", 3000000):
            state["status"] = "blocked"
            state["blocked_reason"] = "token_budget exceeded"
            break

        while step["attempts"] < state.get("max_step_retries", 3):
            step["attempts"] += 1
            try:
                path, usage = builder(state, step)
                add_usage(state, usage)
                enforce_target_files({path})
                rc, out = run_cmd(step.get("verify") or "true")
                if rc == 0:
                    step["done"] = True
                    step["last_error"] = None
                    state["history"].append({"step": step["id"], "event": "done", "ts": now()})
                    save_state(state)
                    steps_this_run += 1
                    break
                step["last_error"] = out[-1500:]
            except Exception as e:
                step["last_error"] = str(e)[-1500:]
            save_state(state)
        else:
            state["status"] = "blocked"
            state["blocked_reason"] = f"step {step['id']} failed: {step.get('last_error','')[:200]}"
            break

    if state["status"] == "in_progress" and all(s["done"] for s in state["steps"]):
        fails = []
        for cmd in done_commands():
            neg = cmd.startswith("!")
            c = cmd[1:].strip() if neg else cmd
            rc, out = run_cmd(c)
            if (neg and rc == 0) or (not neg and rc != 0):
                fails.append(f"{cmd}: {out[-300:]}")
        if fails:
            state["status"] = "blocked"
            state["blocked_reason"] = "; ".join(fails)[:500]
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
            set_output("action", "continue")

if __name__ == "__main__":
    main()
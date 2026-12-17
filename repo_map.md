# sub-agent-1
> skeletree · map≈235 tok · ~92% smaller

## Tree
```
sub-agent-1/
  config.json
  done.md
  README.md
  state.json
  worker_loop.py
```

## Symbols

worker_loop.py
- const LLM_API_KEY
- const LLM_BASE_URL
- const LLM_MODEL
- const GH_PAT
- const OWNER
- const REPO_NAME
- const AGENT_ID
- const TASK
- const EVENT
- const STATE_PATH
- const PLANNER_SYSTEM
- const BUILDER_SYSTEM
- now()
- set_output(key, value)
- set_multiline_output(key, value)
- load_state()
- save_state(state)
- fresh_state(task)
- add_usage(state, usage)
- extract_json(text)
- call_llm(system, user, max_tokens)
- run_cmd(cmd, timeout=300)
- repo_map()
- load_done_md()
- done_commands()
- build_builder_context(state, step)
- planner(state)
- builder(state, step)
- enforce_target_files(allowed)
- emit_report(state)
- main()

---
*Built with [skeletree](https://github.com/daudibrahimhasan/skeletree) by [@daudibrahimhasan](https://github.com/daudibrahimhasan) · daudibrahimhasan@gmail.com*

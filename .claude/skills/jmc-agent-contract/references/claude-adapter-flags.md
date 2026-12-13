# Claude Code Adapter Notes

## Command shape

`ClaudeAdapter.build_invocation()` builds:

```text
claude -p <prompt>
  --model <model>
  --output-format stream-json
  --verbose
  --settings <artifact>/claude-settings.json
  --mcp-config <artifact>/mcp.json
  --strict-mcp-config
  --add-dir <artifact>
  [--allowedTools ...]
  [--tools ...]
  [--permission-mode ...]
  [--effort ...]
  [--max-budget-usd ...]
```

## Flags and gotchas

### `--allowedTools` is not a hard allowlist

It auto-approves listed tools; it does not necessarily remove other tools. To restrict availability, use `--tools` and/or `--disallowedTools`. Plan should be read-only plus `Write` for artifacts; dev needs `Bash`/`Edit` but should not use them for repository-wide discovery.

### `--add-dir`

The artifact directory is outside the workspace. Without `--add-dir`, the plan/dev agent may not be able to write `plan.md`, `diff_summary.md`, or `manifest.json`.

### Effort inheritance

Claude Code reads `CLAUDE_CODE_EFFORT_LEVEL` from the environment. If the parent session uses `max`, a subprocess inherits it unless the stage passes `--effort` or overrides the environment. Set stage effort explicitly.

### Budget

`--max-budget-usd` is a hard stop, not a behavior limit. The agent can spend the whole budget in a non-recoverable state. Pair it with turn/tool-call limits and a commit checkpoint.

### stream-json result

The final result event contains:

```json
{
  "total_cost_usd": 0.0,
  "num_turns": 0,
  "duration_ms": 0,
  "usage": {
    "input_tokens": 0,
    "cache_read_input_tokens": 0,
    "output_tokens": 0
  },
  "terminal_reason": "...",
  "subtype": "...",
  "is_error": false
}
```

Parse this in the attempt runner; do not infer cost from log size.

### Model references

Template model values may reference environment variables. Resolve them before building the command; fail closed if a referenced variable is missing. Never pass a literal `ANTHROPIC_MODEL` to the API.

### Windows-mounted worktrees

Claude Code runs its own `git status` at startup. WSL Git on `/mnt/*` can take minutes. Use a Windows Git shim for every Claude stage using a Windows-mounted worktree, with POSIX-to-Windows argument conversion. Verify `git add/commit` for dev still work.

## Tests

- adapter command contains the expected flags;
- model env reference resolves and fails closed;
- tool restriction is actually passed;
- cost/usage parsing from a stream fixture;
- Windows Git shim injection for plan and dev.

# Jira Mission Control — Project Guide

This file is always-on context for Claude Code. Keep it short; put task-specific procedures in `.claude/skills/`.

## Commands

```bash
./dev.sh start          # backend :8787 + web :5174
./dev.sh status
./dev.sh stop
./dev.sh logs
./dev.sh semble-setup   # optional local code search for plan
./dev.sh sandbox        # fake Jira + demo repo + real agent (:8788/:5175)
./dev.sh sandbox-check  # free sandbox preflight
./dev.sh sandbox-smoke  # paid end-to-end sandbox run

uv run pytest           # backend tests
npm --prefix web run test
npm --prefix web run build

# Diagnose a run without loading multi-MB logs into context
python .claude/skills/jmc-run-triage/scripts/analyze_run.py runs/<run-id>
```

## Architecture

```text
Jira 6.0.5 → FastMCP server → JiraMCPClient
  → FastAPI API / JiraRunController
  → LangGraph: ingest → route → plan → gate_plan → dev → test → jira_sync → retrospect
  → per-attempt workspace + agent (Claude Code / dsh)
  → EventStore/SQLite + SSE → Sessions / RunDetail
  → spans.jsonl + scorecard + knowledge proposals
```

- `app/orchestrator/graph.py` owns control flow and human gates.
- `app/orchestrator/runtime.py` wires nodes and implements plan/dev/test/jira/retrospect.
- `app/execution/attempt.py` owns one attempt: workspace, agent process, manifest, dirty check.
- `app/adapters/` translates routing decisions into Claude Code/dsh commands.
- `app/routing/` is deterministic; it is not an LLM decision.

## Non-negotiable invariants

- Every attempt uses an isolated workspace created from the attempt's base commit.
- A failed or retried attempt must not contaminate downstream stages.
- plan requires human approval before dev.
- Failures stop at a retry gate; there is no silent auto-retry.
- A running attempt can be stopped from Sessions (`stop`). Stop is terminal: terminate the agent process group, preserve artifacts/worktree evidence, and end the run `blocked`; never auto-retry.
- Backend shutdown signals active agents. Startup reconciles interrupted runs and only kills a recorded PID after verifying its start time and run/attempt marker.
- security/internal-only tickets must not fall back to external models.
- The tool never runs `svn commit`, merges, pushes, or deploys for the user.
- Never write credentials, Jira keys, internal hostnames, or local absolute paths into public files.
- `.env`, `projects.yaml`, `runs/`, and local credentials are gitignored; never commit them.

## Routing profiles

- `templates/agents.yaml` defines connection profiles; profiles name env vars only.
- `standard` uses `claude-external`: `ANTHROPIC_BASE_URL` / `ANTHROPIC_AUTH_TOKEN` / `ANTHROPIC_MODEL`.
- `security` uses `claude-internal`: `INTERNAL_ANTHROPIC_BASE_URL` / `INTERNAL_ANTHROPIC_AUTH_TOKEN` / `INTERNAL_ANTHROPIC_MODEL`.
- Missing internal endpoint credentials fail closed; never fall back to an external model.
- Sessions can choose a template and override `agent`/`model` per plan/dev/test; the backend revalidates sensitivity.
- `GET /routing/options` returns sanitized choices; never expose endpoint values or tokens.

## Stage contracts

- **plan**: inspect only, write `plan.md` + optional manifest; do not modify product code; then human gate.
- **dev**: edit the files in the approved plan, commit, write `manifest.json`; do not build or run the acceptance suite.
- **test**: build/test via the configured component matrix and project toolchain (Windows MSBuild where configured).
- **jira_sync**: comment, allowlisted transition, screenshot attachments; failures are evidence and must not be hidden.

## Plan code retrieval

- `app/execution/code_search.py` runs Semble locally before the plan prompt is built.
- It indexes a source-only mirror under `~/.cache/jira-mission-control/code-mirror/<project>` on the local filesystem, not `/mnt/d`; the mirror is reused while the baseline commit is unchanged. Override with `SEMPLE_MIRROR_ROOT`.
- Results are injected as bounded method/chunk candidates; the prompt tells the agent to read only those ranges and avoid repository-wide Grep/Glob.
- Semble is optional and fail-open: missing binary/model or errors emit `code_search` evidence and fall back to normal exploration.
- `./dev.sh semble-setup` creates `.semble-venv` (gitignored). Models are cached locally; query-time traffic stays on the machine.
- Per-project tuning lives in `projects.yaml` under `code_search` (`top_k`, snippet limits, extra queries). `{ticket}` and `{summary}` are available in query templates.

## Cost and context hygiene

- A USD budget is a hard stop, not a behavior control. Prefer a turn/tool-call cap as well.
- Per-stage `max_tool_calls: 0` and `max_budget_usd: 0` explicitly disable those caps; use only for stages whose exploration is intentionally unbounded.
- Cost/turn/tool limits open a human `limit` gate; never auto-retry or silently restart. Choices: continue the same agent session and workspace, summarize then restart a fresh session in the same workspace, or terminate.
- Continue uses Claude `--resume <session-id>` / dsh `--session-id <id>`; the session id is local run evidence and must not be published.
- Bound exploration: use the plan's file list; avoid repository-wide `find`/`grep` and minified/vendor/designer files.
- Commit and write the manifest immediately after editing; verify only after the attempt is recoverable.
- Never load whole `agent.log` files into context; run the triage script first.
- The real agent cost/usage comes from the stream `result` event; `cost_usd=0.0` in spans is a known gap.

## Public repository hygiene

- Use `DEMO-*` and `/path/to/...` in examples.
- Issue drafts live in `todo/issue/`; run the sanitizer skill before creating GitHub issues.
- Do not paste prompts, raw logs, Jira payloads, or credentials into issues or skills.

## Skills

- `jmc-run-triage` — diagnose a blocked/retrying/over-budget run.
- `jmc-agent-contract` — change prompts, adapters, budgets, retries, and cost telemetry safely.
- `jmc-incident-to-issues` — turn an incident analysis into sanitized GitHub issues.

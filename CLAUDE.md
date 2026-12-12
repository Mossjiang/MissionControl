# Jira Mission Control — Project Guide

This file is always-on context for Claude Code. Keep it short; put task-specific procedures in `.claude/skills/`.

## Commands

```bash
./dev.sh start          # backend :8787 + web :5174
./dev.sh status
./dev.sh stop
./dev.sh logs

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
- security/internal-only tickets must not fall back to external models.
- The tool never runs `svn commit`, merges, pushes, or deploys for the user.
- Never write credentials, Jira keys, internal hostnames, or local absolute paths into public files.
- `.env`, `projects.yaml`, `runs/`, and local credentials are gitignored; never commit them.

## Stage contracts

- **plan**: inspect only, write `plan.md` + optional manifest; do not modify product code; then human gate.
- **dev**: edit the files in the approved plan, commit, write `manifest.json`; do not build or run the acceptance suite.
- **test**: build/test via the configured component matrix and project toolchain (Windows MSBuild where configured).
- **jira_sync**: comment, allowlisted transition, screenshot attachments; failures are evidence and must not be hidden.

## Cost and context hygiene

- A USD budget is a hard stop, not a behavior control. Prefer a turn/tool-call cap as well.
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

# Jira Mission Control

[简体中文](README.zh-CN.md)

Local, single-user orchestration for Jira 6.0.5 tickets: read a ticket, route a
task template to per-stage agents/models, run plan → dev → test in isolated
workspaces, sync evidence back to Jira, and keep humans at the gates.

## Current state

- Backend: Python 3.12, FastAPI, LangGraph, SQLite WAL, SSE.
- Web: React + Vite + TypeScript + Tailwind + shadcn-style components.
- Jira: `mcp/jira_6_0_5_mcp/` (FastMCP); writes are disabled by default.
- Security: `security` template forces internal orchestrator + all stages; 0 external calls.
- Execution: git worktree, SVN git-init snapshot, multi-repo file-sync.
- Evaluation: per-run span JSONL + optional Phoenix; `GET /runs/{id}/scorecard`
  and Evaluation cards expose attempts, rework, gates, cost and external calls.
- Knowledge: SQLite FTS5 + jieba; retrospect proposes, you accept/reject on the
  Knowledge page, and only accepted entries are injected into later plans.
- Sessions: free-form chat about a run, backed by the internal dsh model in a
  read-only sandbox; messages are stored as run events.
- Evidence: ticket summary/description, plan, diff, test report and Jira sync
  are shown on the run detail page; component screenshots are captured and
  attached when configured.
- Prompts: each plan/dev attempt snapshots the exact prompt locally, shows it
  in RunDetail and the Evaluation page with retry diffs, and exports only
  `sha256`/length/version to spans.
- RunDetail execution graph: an event-derived Mermaid flowchart shows the real
  plan/gate/dev/test/retry/Jira path; legacy runs mark inferred gates, nodes
  scroll to evidence, and the Mermaid source is copyable.

## Quick start

```bash
uv sync
uv run uvicorn app.main:app --port 8787

npm --prefix web install
npm --prefix web run dev
```

Open `http://localhost:5173`. The API is at `http://127.0.0.1:8787`.

Before the first run, copy `projects.example.yaml` to `projects.yaml` and set
your repository paths and Jira project key. Copy `.env.example` to `.env` and
fill in Jira credentials. Copy `web/.env.example` to `web/.env` for the frontend;
real env files are gitignored.

Create work from **Sessions → New session**: enter a Jira ticket key (for
example, `DEMO-101`). The backend returns immediately, reads the ticket through
the configured Jira MCP bridge, and runs plan in the background. When the plan is
ready the session shows an approval card; approve/reject and retry/abort are all
handled in the session. The Board is a read-only kanban that links into
sessions; Run detail is the read-only evidence page.

## Configuration

- `projects.example.yaml` — sanitized registry template. Copy it to
  `projects.yaml`; the real file is gitignored because it contains local paths
  and Jira project keys.
- `templates/` — `security.yaml`, `standard.yaml`, `routing-policy.yaml`.
- `.env` — backend credentials and optional Phoenix endpoint; start from `.env.example`.
- `web/.env` — frontend Jira browse URL; start from `web/.env.example`.

## Tests

```bash
uv run pytest
npm --prefix web run test
npm --prefix web run build
```

The `tests/pilots/` suite is local-only and uses a real project checkout; it is
not published with the repository.

## Safety

The tool never runs `svn commit`, merges, pushes, or deploys. It never writes
secrets to logs/config snapshots. Security runs must not fall back to external
models.

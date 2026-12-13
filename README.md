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

## Local sandbox

To improve Mission Control itself, use the isolated sandbox: it runs a fake
Jira MCP server, a tiny demo repository, and the real Claude Code agent against
`DEMO-*` tickets. It never reads or writes the real Jira instance.

```bash
./dev.sh sandbox        # backend :8788, web :5175
./dev.sh sandbox-check  # free preflight, no model calls
./dev.sh sandbox-smoke  # one end-to-end run (spends model money)
./dev.sh sandbox-stop
```

State lives in `sandbox/.state/` and `runs-sandbox/`; both are gitignored. See
`sandbox/README.md` for demo tickets, generated configs, and cost guards.

The sandbox also prepares `JMC_SELF`, an independent snapshot of the current
working tree with the real backend and frontend test matrix. Use a `SELF-*`
ticket (for example `SELF-104`) with the `sandbox-self` template to optimize
Mission Control itself.

## Configuration

- `projects.example.yaml` — sanitized registry template. Copy it to
  `projects.yaml`; the real file is gitignored because it contains local paths
  and Jira project keys.
- `templates/` — `security.yaml`, `standard.yaml`, `routing-policy.yaml`.
- `.env` — backend credentials and optional Phoenix endpoint; start from `.env.example`.
- `web/.env` — frontend Jira browse URL; start from `web/.env.example`.

## Agent and model routing

`templates/agents.yaml` defines connection profiles; templates reference a profile per stage.

- `standard` uses Claude Code with `claude-external` (`ANTHROPIC_BASE_URL`, `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_MODEL`);
- `security` uses Claude Code with `claude-internal` (`INTERNAL_ANTHROPIC_BASE_URL`, `INTERNAL_ANTHROPIC_AUTH_TOKEN`, `INTERNAL_ANTHROPIC_MODEL`);
- missing internal credentials fail closed; security runs never fall back to an external model.

When creating a session, choose a template and optionally override the agent/model for plan, dev, or test under **Advanced routing**. The backend revalidates Jira sensitivity, and rejects external overrides for sensitive tickets. The final routing matrix is written to `routing_resolved`; endpoint values and tokens are never stored there.

Per-stage `max_tool_calls: 0` disables the tool-call cap, and `max_budget_usd: 0` omits the Claude Code USD cap. Default templates keep explicit limits; opt out only for stages whose exploration is intentionally unbounded.

### Plan code retrieval (Semble)

The plan stage can use [Semble](https://github.com/MinishLab/semble) to retrieve method-level code chunks before the agent runs. This avoids spending plan turns and context on repository-wide grep/read. Setup is local and optional:

```bash
./dev.sh semble-setup
```

If PyPI file downloads time out, point uv at a mirror first, for example `UV_DEFAULT_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple ./dev.sh semble-setup`.

Semble runs on CPU with no API keys; models are small and cached locally. Source files are mirrored to `~/.cache/jira-mission-control/code-mirror/<project>` so indexing does not stat a slow 9p mount; the mirror is reused while the baseline commit is unchanged. Override the location with `SEMPLE_MIRROR_ROOT`. If the binary or model is missing, plan continues with normal exploration and records a `code_search` event. Tune it per project in `projects.yaml`:

```yaml
code_search:
  enabled: true
  top_k: 10
  max_snippet_lines: 30
  max_chars: 12000
  queries:
    - "{summary} {ticket}"
    - "material outbound red bill project ownership project stock"
```

Paths in the injected candidates are relative to the plan workspace. The prompt instructs the agent to read only the candidate ranges or small windows around them.

When a cost, turn, or tool-call limit is reached, the run opens a **limit gate** instead of failing automatically. You can continue the same agent session and workspace (`--resume` / `--session-id`), summarize the current work and restart with a fresh agent session in the same workspace, or terminate. No automatic retry or restart happens.

A running plan/dev/test attempt can be stopped from the session header. **Stop** sends `SIGTERM` to the agent process group, waits, and escalates to `SIGKILL` only if needed. The run ends `blocked`, artifacts and the worktree stay available for manual recovery, and no retry gate is opened. Backend shutdown signals active agents; on the next startup, interrupted runs are marked stopped and a recorded agent PID is killed only after its start time and run/attempt marker are verified.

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

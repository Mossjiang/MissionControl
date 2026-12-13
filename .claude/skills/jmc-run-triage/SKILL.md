---
name: jmc-run-triage
description: "Use when a Jira Mission Control run is blocked, retrying, over budget, missing artifacts, or has an unusually expensive attempt — triage events, agent logs, prompts, and spans into a compact failure report before changing code or retrying."
---

# Jira Mission Control Run Triage

## Goal

Explain **why** a run is blocked or expensive before anyone retries or edits code. Produce a compact, evidence-backed diagnosis; do not dump multi-MB logs into context.

## Workflow

1. Identify the run directory: `runs/<run-id>/`.
2. Run the deterministic analyzer first:

   ```bash
   python .claude/skills/jmc-run-triage/scripts/analyze_run.py runs/<run-id>
   ```

   Use `--json` for machine-readable output and `--top N` to change the number of tool rows.

3. Read the analyzer output before opening any large file.
4. Read only what is still ambiguous:
   - `runs/<run-id>/artifacts/<attempt>/prompt.json` for prompt metadata;
   - `plan.md` / `manifest.json` for artifacts;
   - the relevant `attempt_finished` / `gate_opened` event payload;
   - a small slice of `agent.log`, never the whole file.
5. Classify the primary failure using `references/failure-taxonomy.md`.
6. Report:
   - current run status and gate;
   - per-attempt stage, result, cost, turns, tools;
   - first-edit position and post-edit spend, if available;
   - primary and secondary failure classes;
   - one recommended next action.
7. Do not modify code or retry while diagnosing. Report first.

## Rules

- Never include prompt bodies, Jira payloads, credentials, internal hostnames, or local absolute paths in the report.
- Prefer counts, hashes, durations, event names, and repo-relative paths.
- The USD budget is not proof of a model problem; check turn count, context growth, tool policy, and artifact state.
- A dirty worktree plus missing manifest is usually a **process/contract** failure, not necessarily a bad code change.
- A stopped attempt (`exit 143`) means the process was terminated; do not describe it as a model failure.
- If the analyzer cannot find a result event, say so explicitly; do not infer cost from log size.

## Reference

- `references/failure-taxonomy.md` — failure classes, signatures, and next actions.

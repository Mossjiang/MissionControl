---
name: jmc-incident-to-issues
description: "Use when an incident analysis, run triage, or production problem must become GitHub issues — split findings into precise, independently actionable issues with evidence, solutions, acceptance criteria, and public-repository sanitization."
---

# Incident to GitHub Issues

## Goal

Turn an analysis into issues that another engineer can implement without re-reading the original logs. Each issue must have one problem, concrete evidence, a solution, and testable acceptance criteria.

## Workflow

1. Start from a completed analysis or a `jmc-run-triage` report. Do not invent evidence.
2. Extract the facts:
   - observable symptom;
   - reproducible metrics (turns, cost, token counts, counts of tool calls);
   - file/function location;
   - root cause;
   - proposed solution;
   - acceptance criteria.
3. Split by ownership:
   - prompt/plan contract;
   - agent/executor budget;
   - retry/workspace;
   - adapter/environment;
   - observability.
4. Sanitize before writing:
   - remove Jira keys, internal hostnames, local absolute paths, credentials, customer data;
   - replace examples with `DEMO-*` and `/path/to/...`;
   - do not paste prompt bodies or raw logs.
5. Run the sanitizer on the drafts:

   ```bash
   .claude/skills/jmc-incident-to-issues/scripts/scan_public_refs.sh todo/issue
   ```

6. Use `assets/issue-template.md` for each issue. Create an Epic when there are multiple related issues.
7. Write drafts under `todo/issue/` first. Do not create GitHub issues until the user approves; creating issues is an outward-facing action.
8. After creation, replace local relative links with issue references and update the Epic checklist.

## Issue quality rules

- Title says the defect/outcome, not "fix bug".
- Evidence is numeric or a specific code path; avoid vague claims.
- Proposed solution explains where and how, not just "improve prompt".
- Acceptance criteria are checkboxes and testable.
- One issue should be implementable in one focused change.
- Include "Out of scope" when a fix could invite scope creep.
- Link the Epic and related issues.

## Do not

- Do not expose internal ticket IDs in a public issue.
- Do not include secrets, tokens, passwords, or full environment files.
- Do not create issues automatically without explicit approval.
- Do not combine unrelated problems into one issue just to reduce count.

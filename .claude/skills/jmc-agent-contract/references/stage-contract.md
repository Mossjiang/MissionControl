# Stage Contract

## plan

**Inputs:** ticket context, accepted project knowledge, base commit.

**Allowed work:** repository inspection, `plan.md`, optional manifest.

**Required output:** `plan.md`; manifest is synthesized if omitted.

**Forbidden:** product-code edits, builds, manual acceptance testing.

**Gate:** `gate_plan`; human approval is required before dev.

**Prompt shape:**

```text
Inspect only. Use the supplied file hints.
Write plan.md to <artifact-dir>.
Do not modify product code.
Keep exploration bounded; stop when the files and approach are clear.
```

## dev

**Inputs:** approved plan, base commit, per-attempt workspace.

**Allowed work:** edit files listed by the plan, commit, write `manifest.json`.

**Required output:** a commit and manifest with `result_commit` and `diff_summary.md`.

**Forbidden:** builds, manual acceptance suites, repository-wide discovery, minified/vendor/designer reads, ad-hoc compilers.

**DONE condition:**

```text
1. required files edited;
2. git commit succeeds;
3. manifest.json contains result_commit;
4. attempt is recoverable (diff/commit exist);
5. stop.
```

**Prompt shape:**

```text
Implement only the approved file changes.
Do not build or test; the test stage owns verification.
After editing, commit and write the manifest before any optional inspection.
```

## test

**Inputs:** accepted dev commit, component matrix, project toolchain.

**Allowed work:** build/test commands from the component configuration, screenshots when enabled.

**Forbidden:** agent-side compiler discovery; WSL substitutes for a Windows toolchain.

**Output:** test report JSON/Markdown, screenshots, pass/fail evidence.

## jira_sync

**Inputs:** accepted test result, ticket key.

**Allowed work:** comment, allowlisted transition, attachments.

**Output:** `jira` record with comment/transition/attachment IDs and errors.

**Important:** Jira write failures are evidence, not a reason to silently report success. The graph currently continues to retrospect; inspect `state.jira.errors` or the `jira_sync` event.

## Prompt invariants

- Include the ticket key, summary/description, and accepted knowledge.
- Do not include secrets, credentials, internal hosts, or local absolute paths.
- Keep the implementation brief separate from acceptance criteria.
- State what is forbidden as clearly as what is required.
- Prefer a hard stop condition over "be thorough".

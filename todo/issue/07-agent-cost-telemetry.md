# observability: record real agent cost and usage in spans and scorecards

**Suggested labels:** `observability`, `cost`, `evaluation`
**Priority:** P1
**Epic:** [00 — Bound dev-stage cost and make retries incremental](./00-epic-dev-stage-cost-and-retry.md)

## Problem

`_run_attempt()` writes a hard-coded cost into the attempt span:

```python
add_attrs(current, ..., cost_usd=0.0)
```

The test span also writes `cost_usd=0.0`. The real Claude result stream contains:

```json
{
  "total_cost_usd": 8.07,
  "usage": {
    "input_tokens": 138280,
    "cache_read_input_tokens": 12341248,
    "output_tokens": 44626
  },
  "num_turns": 145
}
```

Those values remain only in `agent.log`. They are not available to spans, scorecards or the Evaluation page.

Consequences:

- the UI cannot show the real cost of an attempt;
- cost cannot be aggregated by stage;
- budget anomalies cannot be detected from evaluation data;
- cost analysis requires manually parsing logs.

## Proposed solution

- Parse the agent's `result` event in `AttemptRunner`/`SubprocessAgentExecutor`.
- Extend `AttemptResult` with:
  - `total_cost_usd`;
  - `input_tokens`;
  - `cache_read_input_tokens`;
  - `output_tokens`;
  - `num_turns`;
  - `duration_ms`.
- Write these fields to the attempt span and `attempt_finished` event.
- Extend `scorecard.py` to aggregate real cost, cache-read tokens and turns by stage.
- Keep prompt text out of spans; continue recording only hash, length and version.
- Add tests based on `claude_stream.jsonl` and `dsh_events.jsonl`.

## Acceptance criteria

- [ ] plan/dev/test spans contain non-zero real cost.
- [ ] scorecard reports cost, tokens and turns by stage.
- [ ] The Evaluation page displays the real cost.
- [ ] Tests cover both Claude stream-json and dsh NDJSON result formats.
- [ ] No prompt body or credentials are exported.

import { useQuery } from '@tanstack/react-query';
import { Link, useParams } from 'react-router-dom';

import { LogStream } from '../components/LogStream';
import { Markdown } from '../components/Markdown';
import { PromptPanel } from '../components/PromptPanel';
import { RunGraph } from '../components/RunGraph';
import { Timeline } from '../components/Timeline';
import { Badge } from '../components/ui/badge';
import { Card, CardContent, CardHeader, CardTitle } from '../components/ui/card';
import { useRunEvents } from '../hooks/useRunEvents';
import {
  fetchRun,
  fetchScorecard,
  type RunEvent,
} from '../lib/api';

const JIRA_BASE_URL = (
  import.meta.env.VITE_JIRA_BASE_URL ?? 'https://jira.example.com'
).replace(/\/$/, '');

function latestPayload(events: RunEvent[], type: string, key: string): string | null {
  for (let index = events.length - 1; index >= 0; index -= 1) {
    const event = events[index];
    if (event.type === type && typeof event.payload[key] === 'string') {
      return event.payload[key] as string;
    }
  }
  return null;
}

function latestEvent(events: RunEvent[], type: string): RunEvent | null {
  for (let index = events.length - 1; index >= 0; index -= 1) {
    if (events[index].type === type) return events[index];
  }
  return null;
}

function Pre({ children }: { children: string | null }) {
  if (!children) return <p className="text-sm text-[var(--muted)]">No content yet.</p>;
  return (
    <div className="max-h-96 overflow-auto rounded-lg bg-[#fafaf7] p-3">
      <Markdown content={children} />
    </div>
  );
}

export default function RunDetail() {
  const { runId = '' } = useParams();
  const { data, isLoading, error } = useQuery({
    queryKey: ['run', runId],
    queryFn: () => fetchRun(runId),
    enabled: Boolean(runId),
  });
  const { events, connected, error: streamError } = useRunEvents(runId);
  const { data: scorecard } = useQuery({
    queryKey: ['scorecard', runId],
    queryFn: () => fetchScorecard(runId),
    enabled: Boolean(runId),
    retry: false,
  });

  const planContent = latestPayload(events, 'attempt_finished', 'plan_content');
  const diffSummary = latestPayload(events, 'attempt_finished', 'diff_summary');
  const testEvent = latestEvent(events, 'test_finished');
  const testReport =
    testEvent && typeof testEvent.payload.report === 'string'
      ? testEvent.payload.report
      : null;
  const jiraEvent = latestEvent(events, 'jira_sync');
  const ticketEvent = latestEvent(events, 'project_resolved');
  const waitingRetry = data?.status === 'waiting_retry';
  const waitingPlan =
    data?.status === 'planned' ||
    (data?.status === 'in_progress' &&
      Boolean(planContent) &&
      !diffSummary &&
      !waitingRetry);

  if (isLoading) return <p className="text-sm text-[var(--muted)]">Loading run…</p>;
  if (error) {
    return <p className="text-sm text-[var(--danger)]">{(error as Error).message}</p>;
  }
  if (!data) return null;

  return (
    <div className="space-y-4">
      <div id="run-top" className="flex flex-wrap items-center gap-3">
        <h1 className="text-xl font-semibold tracking-tight">{data.run_id}</h1>
        <Badge tone="accent">{data.status}</Badge>
        {data.sensitive ? <Badge tone="danger">security</Badge> : null}
        {/^[A-Z]+-\d+/.test(data.run_id) ? (
          <a
            className="text-xs text-[var(--accent)] hover:underline"
            href={`${JIRA_BASE_URL}/browse/${data.run_id}`}
            target="_blank"
            rel="noreferrer"
          >
            Open in Jira
          </a>
        ) : null}
        <span className="text-xs text-[var(--muted)]">
          {connected ? 'live' : streamError ?? 'connecting'}
        </span>
      </div>

      <Card id="execution-graph">
        <CardHeader>
          <CardTitle>Execution graph</CardTitle>
        </CardHeader>
        <CardContent>
          <RunGraph events={events} summary={data} />
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Human gate</CardTitle>
        </CardHeader>
        <CardContent className="space-y-2 text-sm">
          {waitingRetry ? (
            <p className="text-[var(--warning)]">
              这个 run 正在等待 retry gate。请在 Session 里处理。
            </p>
          ) : waitingPlan ? (
            <p className="text-[var(--accent)]">
              计划已就绪，等待人工审批。请在 Session 里批准或拒绝。
            </p>
          ) : (
            <p className="text-[var(--muted)]">
              当前没有等待处理的闸门；这里只读展示证据。
            </p>
          )}
          <Link
            className="inline-flex h-8 items-center rounded-lg bg-[var(--accent)] px-3 text-xs font-medium text-white hover:opacity-90"
            to={`/sessions?run=${encodeURIComponent(runId)}`}
          >
            在 Session 中处理
          </Link>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Ticket</CardTitle>
        </CardHeader>
        <CardContent className="space-y-2 text-sm">
          {ticketEvent?.payload.summary ? (
            <>
              <p className="font-medium">
                {String(ticketEvent.payload.summary)}
              </p>
              {ticketEvent.payload.description ? (
                <p className="whitespace-pre-wrap text-[var(--muted)]">
                  {String(ticketEvent.payload.description)}
                </p>
              ) : null}
              <div className="flex flex-wrap gap-2 text-xs text-[var(--muted)]">
                <span>Jira status: {String(ticketEvent.payload.ticket_status ?? '—')}</span>
                {Array.isArray(ticketEvent.payload.labels)
                  ? ticketEvent.payload.labels.map((label) => (
                      <Badge key={String(label)} tone="accent">
                        {String(label)}
                      </Badge>
                    ))
                  : null}
              </div>
            </>
          ) : (
            <p className="text-[var(--muted)]">
              Ticket summary is recorded when a run is started from the Board.
            </p>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Run summary</CardTitle>
        </CardHeader>
        <CardContent className="grid gap-2 text-sm md:grid-cols-2">
          <div>Stage: {data.stage ?? '—'}</div>
          <div>Template: {data.template ?? '—'}</div>
          <div>Attempts: {data.attempts}</div>
          <div>Updated: {new Date(data.updated_at).toLocaleString()}</div>
        </CardContent>
      </Card>

      <Card id="prompt">
        <CardHeader>
          <CardTitle>Agent prompt</CardTitle>
        </CardHeader>
        <CardContent>
          <PromptPanel runId={runId} />
        </CardContent>
      </Card>

      <div className="grid gap-4 xl:grid-cols-2">
        <Card id="plan">
          <CardHeader>
            <CardTitle>Plan</CardTitle>
          </CardHeader>
          <CardContent>
            <Pre>{planContent}</Pre>
          </CardContent>
        </Card>
        <Card id="dev-diff">
          <CardHeader>
            <CardTitle>Dev diff summary</CardTitle>
          </CardHeader>
          <CardContent>
            <Pre>{diffSummary}</Pre>
          </CardContent>
        </Card>
        <Card id="test-report">
          <CardHeader>
            <CardTitle>Test report</CardTitle>
          </CardHeader>
          <CardContent>
            <Pre>{testReport}</Pre>
            {testEvent && testEvent.payload.accepted === false ? (
              <p className="mt-2 text-xs text-[var(--danger)]">
                {String(testEvent.payload.reason ?? 'Test failed')}
              </p>
            ) : null}
          </CardContent>
        </Card>
        <Card id="jira-sync">
          <CardHeader>
            <CardTitle>Jira sync</CardTitle>
          </CardHeader>
          <CardContent className="space-y-1 text-sm">
            {jiraEvent ? (
              <>
                <div>Status: {String(jiraEvent.payload.status ?? '—')}</div>
                <div>Comment: {String(jiraEvent.payload.comment_id ?? '—')}</div>
                <pre className="overflow-auto text-xs text-[var(--muted)]">
                  {JSON.stringify(jiraEvent.payload.transition ?? {}, null, 2)}
                </pre>
                {Array.isArray(jiraEvent.payload.errors) &&
                jiraEvent.payload.errors.length > 0 ? (
                  <p className="text-[var(--danger)]">
                    {jiraEvent.payload.errors.join('; ')}
                  </p>
                ) : null}
              </>
            ) : (
              <p className="text-[var(--muted)]">No Jira sync yet.</p>
            )}
          </CardContent>
        </Card>
      </div>

      <Card id="evaluation">
        <CardHeader>
          <CardTitle>Evaluation</CardTitle>
        </CardHeader>
        <CardContent className="space-y-3 text-sm">
          {scorecard?.available ? (
            <>
              <div className="grid gap-2 md:grid-cols-4">
                <div>Attempts: {scorecard.attempts}</div>
                <div>Rework: {scorecard.rework}</div>
                <div>Retries: {scorecard.retries}</div>
                <div>Human gates: {scorecard.human_gate_resolutions}</div>
                <div>Test: {scorecard.test_pass ? 'pass' : 'not passed'}</div>
                <div>Knowledge refs: {scorecard.knowledge_refs}</div>
                <div>Cost: ${scorecard.cost_usd.toFixed(4)}</div>
                <div>Turns: {scorecard.turns}</div>
                <div>
                  Cache read:{' '}
                  {scorecard.cache_read_input_tokens.toLocaleString()} tokens
                </div>
                <div>
                  External calls:{' '}
                  {scorecard.zero_external_calls
                    ? 'none'
                    : scorecard.external_scopes.join(', ')}
                </div>
              </div>
              <table className="w-full text-left text-xs">
                <thead className="text-[var(--muted)]">
                  <tr>
                    <th className="py-1">Stage</th>
                    <th>Attempts</th>
                    <th>Accepted</th>
                    <th>Model</th>
                    <th>Cost</th>
                    <th>Turns</th>
                    <th>Cache read</th>
                    <th>Duration</th>
                  </tr>
                </thead>
                <tbody>
                  {Object.entries(scorecard.by_stage).map(([stage, row]) => (
                    <tr key={stage} className="border-t border-[var(--border)]">
                      <td className="py-1">{stage}</td>
                      <td>{row.attempts}</td>
                      <td>{row.accepted}</td>
                      <td>{row.model ?? '—'}</td>
                      <td>${row.cost_usd.toFixed(4)}</td>
                      <td>{row.turns}</td>
                      <td>{row.cache_read_input_tokens.toLocaleString()}</td>
                      <td>{Math.round(row.duration_ms)} ms</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </>
          ) : (
            <p className="text-[var(--muted)]">
              No span data for this run. Evaluation appears for runs started
              from this app.
            </p>
          )}
        </CardContent>
      </Card>

      <div className="grid gap-4 xl:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>Stage timeline</CardTitle>
          </CardHeader>
          <CardContent>
            <Timeline events={events} />
          </CardContent>
        </Card>
        <Card>
          <CardHeader>
            <CardTitle>Raw event log</CardTitle>
          </CardHeader>
          <CardContent>
            <LogStream events={events} />
          </CardContent>
        </Card>
      </div>
    </div>
  );
}

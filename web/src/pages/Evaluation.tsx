import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router-dom';

import { PromptPanel } from '../components/PromptPanel';
import { Card, CardContent, CardHeader, CardTitle } from '../components/ui/card';
import {
  fetchRuns,
  fetchScorecard,
  type RunSummary,
  type Scorecard,
} from '../lib/api';

export default function Evaluation() {
  const { data = [], isLoading, error } = useQuery({
    queryKey: ['runs'],
    queryFn: fetchRuns,
  });

  if (isLoading) {
    return <p className="text-sm text-[var(--muted)]">Loading scorecards…</p>;
  }
  if (error) {
    return <p className="text-sm text-[var(--danger)]">{(error as Error).message}</p>;
  }

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-xl font-semibold tracking-tight">Evaluation</h1>
        <p className="text-sm text-[var(--muted)]">
          每次 run 的 span 汇总为证据卡：尝试次数、返工、人工闸门、成本、内部/外部调用。
          系统只提供证据，是否调整模板或知识由你决定。
        </p>
      </div>
      <Card>
        <CardHeader>
          <CardTitle>Run scorecards</CardTitle>
        </CardHeader>
        <CardContent className="overflow-auto">
          <table className="w-full min-w-[42rem] text-left text-sm">
            <thead className="text-xs text-[var(--muted)]">
              <tr>
                <th className="py-2">Run</th>
                <th>Template</th>
                <th>Attempts</th>
                <th>Rework</th>
                <th>Test</th>
                <th>External</th>
                <th>Cost</th>
                <th>Turns</th>
                <th>Cache read</th>
                <th>Duration</th>
              </tr>
            </thead>
            <tbody>
              {data.map((run) => (
                <ScorecardRow key={run.run_id} run={run} />
              ))}
            </tbody>
          </table>
          {data.length === 0 ? (
            <p className="py-6 text-sm text-[var(--muted)]">
              No runs yet. Start one from the Board.
            </p>
          ) : null}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Prompt evidence</CardTitle>
        </CardHeader>
        <CardContent className="space-y-3">
          <p className="text-sm text-[var(--muted)]">
            实际发送给 agent 的提示词只保存在本地 run 目录；这里按 run 展开查看，
            retry 时显示与前一次 attempt 的 diff。Phoenix 只记录 sha256。
          </p>
          {data.map((run) => (
            <details
              key={run.run_id}
              className="rounded-lg border border-[var(--border)] px-3 py-2"
            >
              <summary className="cursor-pointer text-sm font-medium">
                {run.run_id}
              </summary>
              <div className="mt-3">
                <PromptPanel runId={run.run_id} />
              </div>
            </details>
          ))}
          {data.length === 0 ? (
            <p className="text-sm text-[var(--muted)]">No runs yet.</p>
          ) : null}
        </CardContent>
      </Card>
    </div>
  );
}

function ScorecardRow({ run }: { run: RunSummary }) {
  const { data: scorecard } = useQuery({
    queryKey: ['scorecard', run.run_id],
    queryFn: () => fetchScorecard(run.run_id),
    retry: false,
  });
  return (
    <tr className="border-t border-[var(--border)]">
      <td className="py-2">
        <Link className="text-[var(--accent)] hover:underline" to={`/runs/${run.run_id}`}>
          {run.run_id}
        </Link>
      </td>
      <td>{run.template ?? '—'}</td>
      <ScorecardCells scorecard={scorecard} />
    </tr>
  );
}

function ScorecardCells({ scorecard }: { scorecard?: Scorecard }) {
  if (!scorecard?.available) {
    return (
      <>
        <td className="text-[var(--muted)]" colSpan={8}>
          no spans
        </td>
      </>
    );
  }
  return (
    <>
      <td>{scorecard.attempts}</td>
      <td>{scorecard.rework}</td>
      <td>{scorecard.test_pass ? 'pass' : 'not passed'}</td>
      <td>{scorecard.zero_external_calls ? 'none' : scorecard.external_scopes.join(', ')}</td>
      <td>${scorecard.cost_usd.toFixed(4)}</td>
      <td>{scorecard.turns}</td>
      <td>{scorecard.cache_read_input_tokens.toLocaleString()}</td>
      <td>{Math.round(scorecard.duration_ms)} ms</td>
    </>
  );
}

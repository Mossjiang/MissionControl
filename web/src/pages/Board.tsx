import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router-dom';

import { RunCard } from '../components/RunCard';
import { fetchRuns, type RunSummary } from '../lib/api';

const COLUMNS: Array<{
  id: string;
  title: string;
  statuses: string[];
}> = [
  {
    id: 'inbox',
    title: 'Inbox',
    statuses: ['unknown', 'starting', 'ingested', 'routed'],
  },
  { id: 'planned', title: 'Planned', statuses: ['planned', 'approved', 'rejected'] },
  { id: 'in_progress', title: 'In Progress', statuses: ['in_progress'] },
  { id: 'testing', title: 'Testing', statuses: ['testing'] },
  { id: 'done', title: 'Done', statuses: ['done'] },
  {
    id: 'blocked',
    title: 'Blocked',
    statuses: ['blocked', 'waiting_retry', 'jira_failed'],
  },
];

function columnFor(run: RunSummary): string {
  return (
    COLUMNS.find((column) => column.statuses.includes(run.status))?.id ?? 'inbox'
  );
}

export default function Board() {
  const { data = [], isLoading, error } = useQuery({
    queryKey: ['runs'],
    queryFn: fetchRuns,
    refetchInterval: 3000,
  });

  if (isLoading) {
    return <p className="text-sm text-[var(--muted)]">Loading runs…</p>;
  }
  if (error) {
    return (
      <p className="text-sm text-[var(--danger)]">
        Failed to load runs: {(error as Error).message}
      </p>
    );
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">Board</h1>
          <p className="text-sm text-[var(--muted)]">
            Runs across all pilot projects. Click a card to open its session;
            gates are handled there.
          </p>
        </div>
        <Link
          className="inline-flex h-9 items-center rounded-lg bg-[var(--accent)] px-3 text-sm font-medium text-white hover:opacity-90"
          to="/sessions?new=1"
        >
          New session
        </Link>
      </div>
      <div className="grid grid-cols-2 gap-3 xl:grid-cols-6">
        {COLUMNS.map((column) => {
          const runs = data.filter((run) => columnFor(run) === column.id);
          return (
            <section key={column.id} className="min-w-0">
              <div className="mb-2 flex items-center justify-between px-1">
                <h2 className="text-xs font-semibold uppercase tracking-wide text-[var(--muted)]">
                  {column.title}
                </h2>
                <span className="text-xs text-[var(--muted)]">{runs.length}</span>
              </div>
              <div className="space-y-2">
                {runs.map((run) => (
                  <RunCard key={run.run_id} run={run} />
                ))}
                {runs.length === 0 ? (
                  <div className="rounded-lg border border-dashed border-[var(--border)] px-2 py-6 text-center text-[11px] text-[var(--muted)]">
                    No runs
                  </div>
                ) : null}
              </div>
            </section>
          );
        })}
      </div>
    </div>
  );
}

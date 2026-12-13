import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router-dom';

import { RunCard } from '../components/RunCard';
import { fetchRuns, type RunSummary } from '../lib/api';
import { groupRunsByProject } from '../lib/projectGroups';

const COLUMNS: Array<{
  id: string;
  title: string;
  statuses: string[];
}> = [
  {
    id: 'inbox',
    title: '收件箱',
    statuses: ['unknown', 'starting', 'ingested', 'routed'],
  },
  { id: 'planned', title: '已计划', statuses: ['planned', 'approved', 'rejected'] },
  { id: 'in_progress', title: '进行中', statuses: ['in_progress'] },
  { id: 'testing', title: '测试中', statuses: ['testing'] },
  { id: 'done', title: '已完成', statuses: ['done'] },
  {
    id: 'blocked',
    title: '阻塞',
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
    return <p className="text-sm text-[var(--muted)]">正在加载任务…</p>;
  }
  if (error) {
    return (
      <p className="text-sm text-[var(--danger)]">
        加载任务失败：{(error as Error).message}
      </p>
    );
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">任务看板</h1>
          <p className="text-sm text-[var(--muted)]">
            按项目分组的任务视图。点击卡片打开任务；人工闸门在任务页处理。
          </p>
        </div>
        <Link
          className="inline-flex h-9 items-center rounded-lg bg-[var(--accent)] px-3 text-sm font-medium text-white hover:opacity-90"
          to="/sessions?new=1"
        >
          新建任务
        </Link>
      </div>
      <div className="grid grid-cols-2 gap-3 xl:grid-cols-6">
        {COLUMNS.map((column) => {
          const runs = data.filter((run) => columnFor(run) === column.id);
          const groups = groupRunsByProject(runs);
          return (
            <section key={column.id} className="min-w-0">
              <div className="mb-2 flex items-center justify-between px-1">
                <h2 className="text-xs font-semibold uppercase tracking-wide text-[var(--muted)]">
                  {column.title}
                </h2>
                <span className="text-xs text-[var(--muted)]">{runs.length}</span>
              </div>
              <div className="space-y-2">
                {groups.map((group) => (
                  <div
                    key={group.projectId ?? '__unassigned__'}
                    className="space-y-2"
                  >
                    <div className="flex items-center justify-between px-1 text-[11px] text-[var(--muted)]">
                      <span className="truncate font-medium">{group.label}</span>
                      <span>{group.runs.length}</span>
                    </div>
                    {group.runs.map((run) => (
                      <RunCard key={run.run_id} run={run} />
                    ))}
                  </div>
                ))}
                {runs.length === 0 ? (
                  <div className="rounded-lg border border-dashed border-[var(--border)] px-2 py-6 text-center text-[11px] text-[var(--muted)]">
                    暂无任务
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

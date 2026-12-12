import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';

import { Chat } from '../components/Chat';
import { Badge } from '../components/ui/badge';
import { Button } from '../components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '../components/ui/card';
import {
  fetchRuns,
  postRunAction,
  startRun,
  type RunSummary,
} from '../lib/api';

const ACTIVE = ['starting', 'planned', 'in_progress', 'waiting_retry', 'testing'];

export default function Sessions() {
  const [searchParams] = useSearchParams();
  const queryClient = useQueryClient();
  const [selected, setSelected] = useState<string | null>(
    searchParams.get('run'),
  );
  const [tab, setTab] = useState<'active' | 'history'>('active');
  const [newOpen, setNewOpen] = useState(searchParams.get('new') === '1');
  const [ticketKey, setTicketKey] = useState('');
  const [filter, setFilter] = useState(searchParams.get('q') ?? '');
  const [creating, setCreating] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);
  const { data = [], isLoading, error } = useQuery({
    queryKey: ['runs'],
    queryFn: fetchRuns,
    refetchInterval: 3000,
  });

  const searchKey = searchParams.toString();
  const resolvedParam = useRef<string | null>(null);
  useEffect(() => {
    const params = new URLSearchParams(searchKey);
    const runId = params.get('run');
    if (runId) setSelected(runId);
    if (params.get('new') === '1') setNewOpen(true);
  }, [searchKey]);
  useEffect(() => {
    const runId = new URLSearchParams(searchKey).get('run');
    if (!runId || resolvedParam.current === runId) return;
    const run = data.find((item) => item.run_id === runId);
    if (run) {
      setTab(ACTIVE.includes(run.status) ? 'active' : 'history');
      resolvedParam.current = runId;
    }
  }, [searchKey, data]);

  const active = data.filter((run) => ACTIVE.includes(run.status));
  const history = data.filter((run) => !ACTIVE.includes(run.status));
  const shown = tab === 'active' ? active : history;
  const normalizedFilter = filter.trim().toLowerCase();
  const filtered = normalizedFilter
    ? shown.filter((run) => run.run_id.toLowerCase().includes(normalizedFilter))
    : shown;
  const selectedRun = data.find((run) => run.run_id === selected);

  async function createSession() {
    const key = ticketKey.trim();
    if (!key || creating) return;
    setCreating(true);
    setCreateError(null);
    try {
      const created = await startRun(key);
      await queryClient.invalidateQueries({ queryKey: ['runs'] });
      setSelected(created.run_id);
      setTab('active');
      setNewOpen(false);
      setTicketKey('');
    } catch (err) {
      setCreateError((err as Error).message);
    } finally {
      setCreating(false);
    }
  }

  async function terminate(runId: string) {
    try {
      await postRunAction(runId, 'abort');
    } catch {
      // The controller may still be busy; the session will surface the next gate.
    }
  }

  if (isLoading) return <p className="text-sm text-[var(--muted)]">Loading sessions…</p>;
  if (error) return <p className="text-sm text-[var(--danger)]">{(error as Error).message}</p>;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">Sessions</h1>
          <p className="text-sm text-[var(--muted)]">
            一个 session 对应一个 Jira 任务。创建后在这里看计划、处理人工闸门、
            跟踪 dev/test 与 Jira 回写。
          </p>
        </div>
        <Button size="sm" onClick={() => setNewOpen((value) => !value)}>
          New session
        </Button>
      </div>
      {newOpen ? (
        <Card>
          <CardHeader>
            <CardTitle className="text-sm">新建 session</CardTitle>
          </CardHeader>
          <CardContent className="space-y-2">
            <label className="block text-xs text-[var(--muted)]">
              Jira ticket key（必填）
              <input
                autoFocus
                className="mt-1 block h-9 w-full max-w-sm rounded-lg border border-[var(--border)] bg-white px-2 text-sm text-[var(--foreground)] outline-none focus:ring-2 focus:ring-[var(--accent)]"
                value={ticketKey}
                onChange={(event) => setTicketKey(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === 'Enter') void createSession();
                }}
                placeholder="DEMO-101"
              />
            </label>
            <p className="text-xs text-[var(--muted)]">
              创建后立即返回；Jira 读取与 plan 在后台执行，计划就绪时会在会话里出现审批卡。
            </p>
            <div className="flex items-center gap-2">
              <Button
                size="sm"
                onClick={() => void createSession()}
                disabled={creating || ticketKey.trim().length === 0}
              >
                {creating ? 'Creating…' : 'Create session'}
              </Button>
              <Button
                size="sm"
                variant="outline"
                onClick={() => setNewOpen(false)}
              >
                Cancel
              </Button>
              {createError ? (
                <span className="text-xs text-[var(--danger)]">{createError}</span>
              ) : null}
            </div>
          </CardContent>
        </Card>
      ) : null}
      <div className="flex flex-wrap items-center gap-2">
        <button
          className={`rounded-lg px-3 py-1.5 text-sm ${tab === 'active' ? 'bg-[var(--accent-soft)] text-[var(--accent)]' : 'text-[var(--muted)]'}`}
          onClick={() => setTab('active')}
        >
          Active ({active.length})
        </button>
        <button
          className={`rounded-lg px-3 py-1.5 text-sm ${tab === 'history' ? 'bg-[var(--accent-soft)] text-[var(--accent)]' : 'text-[var(--muted)]'}`}
          onClick={() => setTab('history')}
        >
          History ({history.length})
        </button>
        <label className="flex items-center gap-2 text-xs text-[var(--muted)]">
          任务号过滤
          <input
            aria-label="按任务号过滤"
            className="h-8 w-52 rounded-lg border border-[var(--border)] bg-white px-2 text-sm text-[var(--foreground)] outline-none focus:ring-2 focus:ring-[var(--accent)]"
            value={filter}
            onChange={(event) => setFilter(event.target.value)}
            placeholder="例如 DEMO-101"
          />
        </label>
        {normalizedFilter ? (
          <span className="text-xs text-[var(--muted)]">
            {filtered.length} / {shown.length}
          </span>
        ) : null}
      </div>
      <div className="grid gap-4 xl:grid-cols-[20rem_1fr]">
        <Card>
          <CardHeader>
            <CardTitle>{tab === 'active' ? 'Active sessions' : 'Past sessions'}</CardTitle>
          </CardHeader>
          <CardContent className="space-y-2">
            {filtered.length === 0 ? (
              <p className="text-sm text-[var(--muted)]">
                {normalizedFilter
                  ? '没有匹配的任务号。'
                  : 'No sessions here.'}
              </p>
            ) : null}
            {filtered.map((run) => (
              <SessionRow
                key={run.run_id}
                run={run}
                selected={selected === run.run_id}
                onSelect={() => setSelected(run.run_id)}
              />
            ))}
          </CardContent>
        </Card>
        {selected ? (
          <Chat
            key={selected}
            runId={selected}
            status={selectedRun?.status}
            onTerminate={terminate}
          />
        ) : (
          <Card>
            <CardContent className="py-10 text-sm text-[var(--muted)]">
              Select a session to open its event stream.
            </CardContent>
          </Card>
        )}
      </div>
    </div>
  );
}

function SessionRow({
  run,
  selected,
  onSelect,
}: {
  run: RunSummary;
  selected: boolean;
  onSelect: () => void;
}) {
  return (
    <button
      onClick={onSelect}
      className={`w-full rounded-lg border px-3 py-2 text-left text-sm ${
        selected
          ? 'border-[var(--accent)] bg-[var(--accent-soft)]'
          : 'border-[var(--border)] hover:bg-[#fafaf8]'
      }`}
    >
      <div className="flex items-center justify-between gap-2">
        <span className="font-medium">{run.run_id}</span>
        <Badge tone="accent">{run.status}</Badge>
      </div>
      <div className="mt-1 text-[11px] text-[var(--muted)]">
        {run.stage ?? '—'} · {run.attempts} attempts
        {run.sensitive ? ' · security' : ''}
      </div>
    </button>
  );
}

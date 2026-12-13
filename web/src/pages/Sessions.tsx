import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';

import { Chat } from '../components/Chat';
import { Badge } from '../components/ui/badge';
import { Button } from '../components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '../components/ui/card';
import {
  fetchRoutingOptions,
  fetchRuns,
  startRun,
  type RunSummary,
  type StageOverride,
} from '../lib/api';
import { stageLabel, statusLabel } from '../lib/labels';
import { groupRunsByProject } from '../lib/projectGroups';

const ACTIVE = [
  'starting',
  'planned',
  'in_progress',
  'stopping',
  'waiting_retry',
  'waiting_limit',
  'testing',
];
const STAGES = ['plan', 'dev', 'test'] as const;
type StageName = (typeof STAGES)[number];
type StageDraft = { agent: '' | 'claude-code' | 'dsh'; model: string };
const EMPTY_STAGE_DRAFTS: Record<StageName, StageDraft> = {
  plan: { agent: '', model: '' },
  dev: { agent: '', model: '' },
  test: { agent: '', model: '' },
};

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
  const [template, setTemplate] = useState('standard');
  const [stageDrafts, setStageDrafts] =
    useState<Record<StageName, StageDraft>>(EMPTY_STAGE_DRAFTS);
  const [creating, setCreating] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);
  const { data = [], isLoading, error } = useQuery({
    queryKey: ['runs'],
    queryFn: fetchRuns,
    refetchInterval: 3000,
  });
  const { data: routingOptions } = useQuery({
    queryKey: ['routing-options'],
    queryFn: fetchRoutingOptions,
    retry: false,
  });
  const templates = routingOptions?.templates ?? [];
  const selectedTemplate = templates.find((item) => item.name === template);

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
  const groups = groupRunsByProject(filtered);
  const selectedRun = data.find((run) => run.run_id === selected);

  function updateStage(stage: StageName, patch: Partial<StageDraft>) {
    setStageDrafts((previous) => ({
      ...previous,
      [stage]: { ...previous[stage], ...patch },
    }));
  }

  async function createSession() {
    const key = ticketKey.trim();
    if (!key || creating) return;
    setCreating(true);
    setCreateError(null);
    const stageOverrides: Record<string, StageOverride> = {};
    for (const stage of STAGES) {
      const draft = stageDrafts[stage];
      const override: StageOverride = {};
      if (draft.agent) override.agent = draft.agent;
      if (draft.model.trim()) override.model = draft.model.trim();
      if (Object.keys(override).length > 0) {
        stageOverrides[stage] = override;
      }
    }
    try {
      const created = await startRun(key, {
        template: template || undefined,
        stage_overrides:
          Object.keys(stageOverrides).length > 0
            ? stageOverrides
            : undefined,
      });
      await queryClient.invalidateQueries({ queryKey: ['runs'] });
      setSelected(created.run_id);
      setTab('active');
      setNewOpen(false);
      setTicketKey('');
      setStageDrafts(EMPTY_STAGE_DRAFTS);
    } catch (err) {
      setCreateError((err as Error).message);
    } finally {
      setCreating(false);
    }
  }

  if (isLoading) return <p className="text-sm text-[var(--muted)]">正在加载任务…</p>;
  if (error) return <p className="text-sm text-[var(--danger)]">加载任务失败：{(error as Error).message}</p>;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">任务</h1>
          <p className="text-sm text-[var(--muted)]">
            一个任务对应一个 Jira 工单。创建后在这里看计划、处理人工闸门、
            跟踪开发/测试与 Jira 回写。
          </p>
        </div>
        <Button size="sm" onClick={() => setNewOpen((value) => !value)}>
          新建任务
        </Button>
      </div>
      {newOpen ? (
        <Card>
          <CardHeader>
            <CardTitle className="text-sm">新建任务</CardTitle>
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
              创建后立即返回；Jira 读取与计划在后台执行，计划就绪时会在任务里出现审批卡。
            </p>
            <label className="block text-xs text-[var(--muted)]">
              模板
              <select
                className="mt-1 block h-9 w-full max-w-sm rounded-lg border border-[var(--border)] bg-white px-2 text-sm"
                value={template}
                onChange={(event) => setTemplate(event.target.value)}
              >
                {templates.length === 0 ? (
                  <>
                    <option value="standard">standard</option>
                    <option value="security">security</option>
                  </>
                ) : (
                  templates.map((item) => (
                    <option key={item.name} value={item.name}>
                      {item.name}
                      {item.internal_only ? ' · 仅内部' : ''}
                    </option>
                  ))
                )}
              </select>
            </label>
            <details className="rounded-lg border border-[var(--border)] bg-[#fafaf7] p-3">
              <summary className="cursor-pointer text-xs font-medium text-[var(--muted)]">
                高级路由（可选）
              </summary>
              <p className="mt-2 text-[11px] text-[var(--muted)]">
                安全工单会被后端强制到 internal-only 模板；外部模型覆盖会被拒绝。
              </p>
              <div className="mt-2 space-y-2">
                {STAGES.map((stage) => {
                  const current = selectedTemplate?.stages[stage];
                  return (
                    <div
                      key={stage}
                      className="grid gap-2 md:grid-cols-[5rem_9rem_1fr] md:items-center"
                    >
                      <span className="text-xs font-medium">{stage}</span>
                      <select
                        aria-label={`${stage} agent`}
                        className="h-8 rounded-lg border border-[var(--border)] bg-white px-2 text-xs"
                        value={stageDrafts[stage].agent}
                        onChange={(event) =>
                          updateStage(stage, {
                            agent: event.target.value as StageDraft['agent'],
                          })
                        }
                      >
                        <option value="">继承模板</option>
                        {(routingOptions?.agents ?? ['claude-code', 'dsh']).map(
                          (agent) => (
                            <option key={agent} value={agent}>
                              {agent}
                            </option>
                          ),
                        )}
                      </select>
                      <input
                        aria-label={`${stage} model`}
                        className="h-8 rounded-lg border border-[var(--border)] bg-white px-2 text-xs"
                        value={stageDrafts[stage].model}
                        onChange={(event) =>
                          updateStage(stage, { model: event.target.value })
                        }
                        placeholder={
                          current?.model
                            ? `继承：${current.model}`
                            : '继承模板模型'
                        }
                      />
                    </div>
                  );
                })}
              </div>
              {selectedTemplate ? (
                <p className="mt-2 text-[11px] text-[var(--muted)]">
                  {selectedTemplate.name}:{' '}
                  {Object.entries(selectedTemplate.stages)
                    .map(
                      ([stage, value]) =>
                        `${stage}=${value.agent ?? '-'}/${value.model ?? '-'}`,
                    )
                    .join(' · ')}
                </p>
              ) : null}
            </details>
            <div className="flex items-center gap-2">
              <Button
                size="sm"
                onClick={() => void createSession()}
                disabled={creating || ticketKey.trim().length === 0}
              >
                {creating ? '正在创建…' : '创建任务'}
              </Button>
              <Button
                size="sm"
                variant="outline"
                onClick={() => setNewOpen(false)}
              >
                取消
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
          进行中 ({active.length})
        </button>
        <button
          className={`rounded-lg px-3 py-1.5 text-sm ${tab === 'history' ? 'bg-[var(--accent-soft)] text-[var(--accent)]' : 'text-[var(--muted)]'}`}
          onClick={() => setTab('history')}
        >
          历史 ({history.length})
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
            <CardTitle>{tab === 'active' ? '进行中的任务' : '历史任务'}</CardTitle>
          </CardHeader>
          <CardContent className="space-y-2">
            {filtered.length === 0 ? (
              <p className="text-sm text-[var(--muted)]">
                {normalizedFilter
                  ? '没有匹配的任务号。'
                  : '暂无任务。'}
              </p>
            ) : null}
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
                  <SessionRow
                    key={run.run_id}
                    run={run}
                    selected={selected === run.run_id}
                    onSelect={() => setSelected(run.run_id)}
                  />
                ))}
              </div>
            ))}
          </CardContent>
        </Card>
        {selected ? (
          <Chat
            key={selected}
            runId={selected}
            status={selectedRun?.status}
          />
        ) : (
          <Card>
            <CardContent className="py-10 text-sm text-[var(--muted)]">
              选择一个任务查看事件流。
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
        <Badge tone="accent">{statusLabel(run.status)}</Badge>
      </div>
      <div className="mt-1 text-[11px] text-[var(--muted)]">
        {stageLabel(run.stage)} · {run.attempts} 次尝试
        {run.sensitive ? ' · 安全' : ''}
      </div>
    </button>
  );
}

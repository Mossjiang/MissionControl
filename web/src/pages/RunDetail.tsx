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
import { stageLabel, statusLabel } from '../lib/labels';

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
  if (!children) return <p className="text-sm text-[var(--muted)]">暂无内容。</p>;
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
  const stopping = data?.status === 'stopping';
  const waitingLimit = data?.status === 'waiting_limit';
  const waitingRetry = data?.status === 'waiting_retry';
  const waitingPlan =
    data?.status === 'planned' ||
    (data?.status === 'in_progress' &&
      Boolean(planContent) &&
      !diffSummary &&
      !waitingRetry);

  if (isLoading) return <p className="text-sm text-[var(--muted)]">正在加载运行…</p>;
  if (error) {
    return <p className="text-sm text-[var(--danger)]">加载运行失败：{(error as Error).message}</p>;
  }
  if (!data) return null;

  return (
    <div className="space-y-4">
      <div id="run-top" className="flex flex-wrap items-center gap-3">
        <h1 className="text-xl font-semibold tracking-tight">{data.run_id}</h1>
        <Badge tone="accent">{statusLabel(data.status)}</Badge>
        {data.sensitive ? <Badge tone="danger">安全</Badge> : null}
        {/^[A-Z]+-\d+/.test(data.run_id) ? (
          <a
            className="text-xs text-[var(--accent)] hover:underline"
            href={`${JIRA_BASE_URL}/browse/${data.run_id}`}
            target="_blank"
            rel="noreferrer"
          >
            在 Jira 中打开
          </a>
        ) : null}
        <span className="text-xs text-[var(--muted)]">
          {connected ? '实时' : streamError ?? '连接中'}
        </span>
      </div>

      <Card id="execution-graph">
        <CardHeader>
          <CardTitle>执行图</CardTitle>
        </CardHeader>
        <CardContent>
          <RunGraph events={events} summary={data} />
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>人工闸门</CardTitle>
        </CardHeader>
        <CardContent className="space-y-2 text-sm">
          {stopping ? (
            <p className="text-[var(--warning)]">
              正在停止 agent，等待进程退出并保存证据…
            </p>
          ) : waitingLimit ? (
            <p className="text-[var(--warning)]">
              这个 run 达到限额，正在等待你选择继续、总结后重启或终止。请在任务页处理。
            </p>
          ) : waitingRetry ? (
            <p className="text-[var(--warning)]">
              这个 run 正在等待重试闸门。请在任务页处理。
            </p>
          ) : waitingPlan ? (
            <p className="text-[var(--accent)]">
              计划已就绪，等待人工审批。请在任务页批准或拒绝。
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
            在任务中处理
          </Link>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>工单</CardTitle>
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
                <span>Jira 状态：{String(ticketEvent.payload.ticket_status ?? '—')}</span>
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
              从看板启动任务时会记录工单摘要。
            </p>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>运行摘要</CardTitle>
        </CardHeader>
        <CardContent className="grid gap-2 text-sm md:grid-cols-2">
          <div>阶段：{stageLabel(data.stage)}</div>
          <div>模板：{data.template ?? '—'}</div>
          <div>尝试次数：{data.attempts}</div>
          <div>更新时间：{new Date(data.updated_at).toLocaleString('zh-CN')}</div>
        </CardContent>
      </Card>

      <Card id="prompt">
        <CardHeader>
          <CardTitle>Agent 提示词</CardTitle>
        </CardHeader>
        <CardContent>
          <PromptPanel runId={runId} />
        </CardContent>
      </Card>

      <div className="grid gap-4 xl:grid-cols-2">
        <Card id="plan">
          <CardHeader>
            <CardTitle>计划</CardTitle>
          </CardHeader>
          <CardContent>
            <Pre>{planContent}</Pre>
          </CardContent>
        </Card>
        <Card id="dev-diff">
          <CardHeader>
            <CardTitle>开发差异摘要</CardTitle>
          </CardHeader>
          <CardContent>
            <Pre>{diffSummary}</Pre>
          </CardContent>
        </Card>
        <Card id="test-report">
          <CardHeader>
            <CardTitle>测试报告</CardTitle>
          </CardHeader>
          <CardContent>
            <Pre>{testReport}</Pre>
            {testEvent && testEvent.payload.accepted === false ? (
              <p className="mt-2 text-xs text-[var(--danger)]">
                {String(testEvent.payload.reason ?? '测试未通过')}
              </p>
            ) : null}
          </CardContent>
        </Card>
        <Card id="jira-sync">
          <CardHeader>
            <CardTitle>Jira 回写</CardTitle>
          </CardHeader>
          <CardContent className="space-y-1 text-sm">
            {jiraEvent ? (
              <>
                <div>状态：{String(jiraEvent.payload.status ?? '—')}</div>
                <div>评论 ID：{String(jiraEvent.payload.comment_id ?? '—')}</div>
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
              <p className="text-[var(--muted)]">暂无 Jira 回写。</p>
            )}
          </CardContent>
        </Card>
      </div>

      <Card id="evaluation">
        <CardHeader>
          <CardTitle>评估</CardTitle>
        </CardHeader>
        <CardContent className="space-y-3 text-sm">
          {scorecard?.available ? (
            <>
              <div className="grid gap-2 md:grid-cols-4">
                <div>尝试次数：{scorecard.attempts}</div>
                <div>返工：{scorecard.rework}</div>
                <div>重试：{scorecard.retries}</div>
                <div>人工闸门：{scorecard.human_gate_resolutions}</div>
                <div>测试：{scorecard.test_pass ? '通过' : '未通过'}</div>
                <div>知识引用：{scorecard.knowledge_refs}</div>
                <div>成本：${scorecard.cost_usd.toFixed(4)}</div>
                <div>轮次：{scorecard.turns}</div>
                <div>
                  缓存读取：{' '}
                  {scorecard.cache_read_input_tokens.toLocaleString('zh-CN')} tokens
                </div>
                <div>
                  外部调用：{' '}
                  {scorecard.zero_external_calls
                    ? '无'
                    : scorecard.external_scopes.join(', ')}
                </div>
              </div>
              <table className="w-full text-left text-xs">
                <thead className="text-[var(--muted)]">
                  <tr>
                    <th className="py-1">阶段</th>
                    <th>尝试</th>
                    <th>已接受</th>
                    <th>模型</th>
                    <th>成本</th>
                    <th>轮次</th>
                    <th>缓存读取</th>
                    <th>耗时</th>
                  </tr>
                </thead>
                <tbody>
                  {Object.entries(scorecard.by_stage).map(([stage, row]) => (
                    <tr key={stage} className="border-t border-[var(--border)]">
                      <td className="py-1">{stageLabel(stage)}</td>
                      <td>{row.attempts}</td>
                      <td>{row.accepted}</td>
                      <td>{row.model ?? '—'}</td>
                      <td>${row.cost_usd.toFixed(4)}</td>
                      <td>{row.turns}</td>
                      <td>{row.cache_read_input_tokens.toLocaleString('zh-CN')}</td>
                      <td>{Math.round(row.duration_ms)} 毫秒</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </>
          ) : (
            <p className="text-[var(--muted)]">
              这个 run 暂无 span 数据。从本应用启动的任务会显示评估。
            </p>
          )}
        </CardContent>
      </Card>

      <div className="grid gap-4 xl:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>阶段时间线</CardTitle>
          </CardHeader>
          <CardContent>
            <Timeline events={events} />
          </CardContent>
        </Card>
        <Card>
          <CardHeader>
            <CardTitle>原始事件日志</CardTitle>
          </CardHeader>
          <CardContent>
            <LogStream events={events} />
          </CardContent>
        </Card>
      </div>
    </div>
  );
}

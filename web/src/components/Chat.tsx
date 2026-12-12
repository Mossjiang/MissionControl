import { Link } from 'react-router-dom';
import { useEffect, useState } from 'react';

import { useRunEvents } from '../hooks/useRunEvents';
import { postRunAction, sendMessage, type RunEvent } from '../lib/api';
import { Badge } from './ui/badge';
import { Button } from './ui/button';
import { Card, CardContent, CardHeader, CardTitle } from './ui/card';

const HIDDEN_FROM_EVENT_LOG = new Set(['user_message', 'assistant_message']);
const RETRY_MODE_LABELS: Record<string, string> = {
  'continue-from-patch': '继续应用上次 diff',
  'restart-clean': '从基线重来',
  'fix-in-dev': '回到 dev 修复',
  retry: '重新跑测试',
};
const LABELS: Record<string, string> = {
  project_resolved: '项目定位',
  routing_resolved: '模型路由',
  attempt_started: '阶段开始',
  attempt_finished: '阶段结束',
  test_finished: '测试完成',
  jira_sync: 'Jira 回写',
  retrospect: '复盘',
  knowledge_retrieved: '知识检索',
  screenshots_captured: '截图证据',
  session_created: 'Session 创建',
  session_failed: 'Session 失败',
  gate_opened: '等待人工',
  gate_resolved: '人工已处理',
  action_failed: '操作失败',
};

function messageText(event: RunEvent): string {
  return typeof event.payload.message === 'string' ? event.payload.message : '';
}

function latestEvent(events: RunEvent[], type: string): RunEvent | null {
  for (let index = events.length - 1; index >= 0; index -= 1) {
    if (events[index].type === type) return events[index];
  }
  return null;
}

export function Chat({
  runId,
  status,
  onTerminate,
}: {
  runId: string;
  status?: string;
  onTerminate: (runId: string) => void;
}) {
  const { events, connected, error } = useRunEvents(runId);
  const [draft, setDraft] = useState('');
  const [sending, setSending] = useState(false);
  const [sendError, setSendError] = useState<string | null>(null);
  const [acting, setActing] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [dismissedGate, setDismissedGate] = useState<number | null>(null);
  const [retryMode, setRetryMode] = useState<string>('restart-clean');

  const messages = events.filter(
    (event) =>
      event.type === 'user_message' || event.type === 'assistant_message',
  );
  const timeline = events.filter(
    (event) => !HIDDEN_FROM_EVENT_LOG.has(event.type),
  );
  const lastGateOpened = latestEvent(events, 'gate_opened');
  const lastGateResolved = latestEvent(events, 'gate_resolved');
  const activeGate =
    lastGateOpened &&
    lastGateOpened.seq !== dismissedGate &&
    (!lastGateResolved || lastGateOpened.seq > lastGateResolved.seq)
      ? lastGateOpened
      : null;
  const planEvent = [...events]
    .reverse()
    .find(
      (event) =>
        event.type === 'attempt_finished' &&
        event.payload.stage === 'plan' &&
        typeof event.payload.plan_content === 'string',
    );
  const planContent =
    typeof planEvent?.payload.plan_content === 'string'
      ? planEvent.payload.plan_content
      : null;
  const failedEvent =
    latestEvent(events, 'attempt_finished')?.payload.accepted === false
      ? latestEvent(events, 'attempt_finished')
      : latestEvent(events, 'test_finished')?.payload.accepted === false
        ? latestEvent(events, 'test_finished')
        : null;
  const retryFallback =
    !activeGate && status === 'waiting_retry' && failedEvent !== null;
  const retryGate = activeGate?.payload.gate === 'retry' || retryFallback;
  const sessionFailed = latestEvent(events, 'session_failed');
  const actionFailed = latestEvent(events, 'action_failed');
  const retryPayload = activeGate?.payload ?? failedEvent?.payload ?? {};
  const retryModes = Array.isArray(retryPayload.retry_modes)
    ? retryPayload.retry_modes.map(String)
    : [];
  const defaultRetryMode =
    typeof retryPayload.default_mode === 'string'
      ? retryPayload.default_mode
      : 'restart-clean';
  const retrySummary =
    typeof retryPayload.diff_summary === 'string' && retryPayload.diff_summary
      ? retryPayload.diff_summary
      : typeof retryPayload.failure_summary === 'string' &&
          retryPayload.failure_summary
        ? retryPayload.failure_summary
        : '';

  useEffect(() => {
    setRetryMode(defaultRetryMode);
  }, [defaultRetryMode]);

  async function act(
    action: 'approve' | 'reject' | 'retry' | 'abort',
    decision?: Record<string, unknown>,
  ) {
    setActing(action);
    setActionError(null);
    try {
      await postRunAction(
        runId,
        action,
        decision ?? (action === 'approve' ? { approved: true } : undefined),
      );
      if (activeGate) setDismissedGate(activeGate.seq);
    } catch (err) {
      setActionError((err as Error).message);
    } finally {
      setActing(null);
    }
  }

  async function submit() {
    const message = draft.trim();
    if (!message || sending) return;
    setSending(true);
    setSendError(null);
    try {
      await sendMessage(runId, message);
      setDraft('');
    } catch (err) {
      setSendError((err as Error).message);
    } finally {
      setSending(false);
    }
  }

  return (
    <Card className="flex min-h-[32rem] flex-col">
      <CardHeader className="flex-row items-center justify-between">
        <div>
          <div className="flex items-center gap-2">
            <CardTitle>{runId}</CardTitle>
            {status ? (
              <Badge
                tone={
                  status === 'blocked'
                    ? 'danger'
                    : status === 'planned' || status === 'waiting_retry'
                      ? 'warning'
                      : 'accent'
                }
              >
                {status}
              </Badge>
            ) : null}
          </div>
          <p className="mt-1 text-xs text-[var(--muted)]">
            {connected ? 'live session' : error ?? 'connecting'}
          </p>
        </div>
        <div className="flex gap-2">
          <Link
            className="inline-flex h-7 items-center rounded-lg border border-[var(--border)] bg-[var(--panel)] px-2 text-xs font-medium hover:bg-[var(--accent-soft)]"
            to={`/runs/${runId}`}
          >
            Open run
          </Link>
          <Button
            size="sm"
            variant="danger"
            onClick={() => onTerminate(runId)}
            disabled={
              status === 'done' || status === 'blocked' || status === 'starting'
            }
          >
            Terminate
          </Button>
        </div>
      </CardHeader>
      <CardContent className="flex flex-1 flex-col gap-3 overflow-hidden">
        <div className="flex-1 space-y-3 overflow-auto pr-1">
          {messages.length === 0 ? (
            <p className="text-sm text-[var(--muted)]">
              还没有对话。你可以直接问当前 run 的计划、改动、测试或 Jira
              回写情况。
            </p>
          ) : null}
          {messages.map((event) => {
            const mine = event.type === 'user_message';
            return (
              <div
                key={`${event.seq}-${event.type}`}
                className={`flex ${mine ? 'justify-end' : 'justify-start'}`}
              >
                <div
                  className={`max-w-[85%] whitespace-pre-wrap rounded-2xl px-3 py-2 text-sm ${
                    mine
                      ? 'bg-[var(--accent)] text-white'
                      : 'border border-[var(--border)] bg-[#fafaf7]'
                  }`}
                >
                  {messageText(event)}
                  {!mine && event.payload.error ? (
                    <p className="mt-1 text-[11px] text-[var(--danger)]">
                      {String(event.payload.error)}
                    </p>
                  ) : null}
                </div>
              </div>
            );
          })}
          {status === 'starting' ? (
            <p className="text-sm text-[var(--accent)]">
              正在读取 Jira 并生成计划，plan 完成后会在这里请求审批…
            </p>
          ) : null}
          {sessionFailed ? (
            <div className="rounded-xl border border-[var(--danger)] bg-[#fdecec] px-3 py-2 text-sm">
              <p className="font-medium text-[var(--danger)]">Session 启动失败</p>
              <p className="mt-1 whitespace-pre-wrap">
                {String(sessionFailed.payload.reason ?? '')}
              </p>
            </div>
          ) : null}
          {activeGate?.payload.gate === 'plan' ? (
            <div className="rounded-xl border border-[var(--warning)] bg-[#fff8ec] p-3 text-sm">
              <div className="flex items-center gap-2">
                <Badge tone="warning">等待审批</Badge>
                <span className="text-xs text-[var(--muted)]">plan gate</span>
              </div>
              <p className="mt-2 font-medium">计划已就绪，批准后进入 dev。</p>
              {planContent ? (
                <pre className="mt-2 max-h-56 overflow-auto whitespace-pre-wrap rounded-lg bg-white/70 p-3 text-xs leading-5">
                  {planContent.slice(0, 2500)}
                  {planContent.length > 2500 ? '\n…（完整计划见 Open run）' : ''}
                </pre>
              ) : null}
              <div className="mt-2 flex flex-wrap gap-2">
                <Button
                  size="sm"
                  onClick={() => void act('approve')}
                  disabled={acting !== null}
                >
                  Approve plan
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => void act('reject')}
                  disabled={acting !== null}
                >
                  Reject
                </Button>
                <Link
                  className="inline-flex h-7 items-center px-2 text-xs text-[var(--accent)] hover:underline"
                  to={`/runs/${runId}`}
                >
                  查看完整证据
                </Link>
              </div>
            </div>
          ) : null}
          {retryGate ? (
            <div className="rounded-xl border border-[var(--danger)] bg-[#fdf1f1] p-3 text-sm">
              <div className="flex items-center gap-2">
                <Badge tone="danger">等待处理</Badge>
                <span className="text-xs text-[var(--muted)]">
                  retry gate · {String(activeGate?.payload.stage ?? failedEvent?.stage ?? '')}
                </span>
              </div>
              <p className="mt-2 whitespace-pre-wrap">
                {String(
                  activeGate?.payload.reason ??
                    failedEvent?.payload.reason ??
                    '阶段失败，等待重试或终止。',
                )}
              </p>
              {retrySummary ? (
                <pre className="mt-2 max-h-56 overflow-auto whitespace-pre-wrap rounded-lg bg-white/70 p-3 text-xs leading-5">
                  {retrySummary.slice(0, 3000)}
                </pre>
              ) : null}
              {retryModes.length > 1 ? (
                <div className="mt-2 flex flex-wrap gap-3 text-xs">
                  {retryModes.map((mode) => (
                    <label key={mode} className="flex items-center gap-1">
                      <input
                        type="radio"
                        name={`retry-mode-${runId}`}
                        checked={retryMode === mode}
                        onChange={() => setRetryMode(mode)}
                      />
                      {RETRY_MODE_LABELS[mode] ?? mode}
                    </label>
                  ))}
                </div>
              ) : null}
              <div className="mt-2 flex flex-wrap gap-2">
                <Button
                  size="sm"
                  onClick={() => void act('retry', { mode: retryMode })}
                  disabled={acting !== null}
                >
                  Retry
                </Button>
                <Button
                  size="sm"
                  variant="danger"
                  onClick={() => void act('abort')}
                  disabled={acting !== null}
                >
                  Abort
                </Button>
              </div>
            </div>
          ) : null}
          {actionError ? (
            <p className="text-xs text-[var(--danger)]">{actionError}</p>
          ) : null}
          {actionFailed ? (
            <p className="text-xs text-[var(--danger)]">
              操作失败：{String(actionFailed.payload.reason ?? '')}
            </p>
          ) : null}
          {sending ? (
            <p className="text-xs text-[var(--muted)]">Agent 正在回复…</p>
          ) : null}
          <details className="rounded-lg border border-[var(--border)] px-3 py-2">
            <summary className="cursor-pointer text-xs text-[var(--muted)]">
              Run events ({timeline.length})
            </summary>
            <div className="mt-2 space-y-2">
              {timeline.map((event) => (
                <div
                  key={`${event.seq}-${event.type}`}
                  className="rounded-lg border border-[var(--border)] px-3 py-2"
                >
                  <div className="flex items-center gap-2">
                    <Badge
                      tone={
                        event.type === 'attempt_finished' &&
                        event.payload.accepted === false
                          ? 'danger'
                          : 'accent'
                      }
                    >
                      {LABELS[event.type] ?? event.type}
                    </Badge>
                    {event.stage ? (
                      <span className="text-[11px] text-[var(--muted)]">
                        {event.stage}
                      </span>
                    ) : null}
                  </div>
                  <pre className="mt-1 max-h-40 overflow-auto whitespace-pre-wrap text-[11px] text-[var(--muted)]">
                    {JSON.stringify(event.payload, null, 2)}
                  </pre>
                </div>
              ))}
            </div>
          </details>
        </div>
        <div className="border-t border-[var(--border)] pt-3">
          {sendError ? (
            <p className="mb-2 text-xs text-[var(--danger)]">{sendError}</p>
          ) : null}
          <div className="flex items-end gap-2">
            <textarea
              className="min-h-10 flex-1 resize-y rounded-lg border border-[var(--border)] bg-white px-3 py-2 text-sm outline-none focus:border-[var(--accent)]"
              rows={2}
              placeholder="问关于这个 run 的问题，或请 agent 解释下一步…"
              value={draft}
              onChange={(event) => setDraft(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === 'Enter' && !event.shiftKey) {
                  event.preventDefault();
                  void submit();
                }
              }}
            />
            <Button
              size="sm"
              onClick={() => void submit()}
              disabled={sending || draft.trim().length === 0}
            >
              发送
            </Button>
          </div>
          <p className="mt-1 text-[11px] text-[var(--muted)]">
            对话使用内部 dsh 模型，只读沙箱；不会修改代码或 Jira。
          </p>
        </div>
      </CardContent>
    </Card>
  );
}

import { Link } from 'react-router-dom';
import { useEffect, useState } from 'react';

import { useRunEvents } from '../hooks/useRunEvents';
import { postRunAction, sendMessage, type RunAction, type RunEvent } from '../lib/api';
import { stageLabel, statusLabel } from '../lib/labels';
import { Badge } from './ui/badge';
import { Button } from './ui/button';
import { Card, CardContent, CardHeader, CardTitle } from './ui/card';
import { Markdown } from './Markdown';

const HIDDEN_FROM_EVENT_LOG = new Set([
  'user_message',
  'assistant_message',
  'review_request',
  'review_decision',
]);
const RETRY_MODE_LABELS: Record<string, string> = {
  'continue-from-patch': '继续应用上次 diff',
  'restart-clean': '从基线重来',
  'fix-in-dev': '回到 dev 修复',
  retry: '重新跑测试',
};
const ACTION_LABELS: Record<string, string> = {
  approve: '已批准',
  reject: '已拒绝',
  retry: '要求重试',
  abort: '已终止',
  stop: '已终止',
  'limit-continue': '继续当前会话',
  'limit-restart': '总结后重启',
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
  code_search: '代码检索',
  screenshots_captured: '截图证据',
  session_created: '任务创建',
  session_failed: '任务失败',
  gate_opened: '等待人工',
  gate_resolved: '人工已处理',
  limit_reached: '限额触发',
  action_failed: '操作失败',
  agent_started: 'Agent 启动',
  run_stop_requested: '正在停止',
  run_stopped: '已停止',
};

type ReviewRequest = {
  event: RunEvent;
  gateSeq: number | null;
  payload: Record<string, unknown>;
  decision?: { event: RunEvent; text: string };
};

type ConversationItem =
  | { kind: 'message'; seq: number; event: RunEvent }
  | { kind: 'review'; seq: number; review: ReviewRequest }
  | { kind: 'decision'; seq: number; event: RunEvent };

function messageText(event: RunEvent): string {
  return typeof event.payload.message === 'string' ? event.payload.message : '';
}

function latestEvent(events: RunEvent[], type: string): RunEvent | null {
  for (let index = events.length - 1; index >= 0; index -= 1) {
    if (events[index].type === type) return events[index];
  }
  return null;
}

function textValue(value: unknown): string | null {
  return typeof value === 'string' ? value : null;
}

function reviewMessage(payload: Record<string, unknown>): string {
  const explicit = textValue(payload.message);
  if (explicit) return explicit;
  if (payload.gate === 'plan') return '计划已就绪，批准后进入 dev。';
  if (payload.gate === 'limit') {
    return '阶段达到限额，等待人工决定继续、总结后重启或终止。';
  }
  if (payload.type === 'project_unresolved') {
    return textValue(payload.question) ?? '项目未映射，等待人工选择。';
  }
  return textValue(payload.reason) ?? '阶段失败，等待人工决定重试或终止。';
}

function reviewLabel(payload: Record<string, unknown>): string {
  if (payload.gate === 'plan') return '计划闸门';
  if (payload.gate === 'retry') return '重试闸门';
  if (payload.gate === 'limit') return '限额闸门';
  if (payload.type === 'project_unresolved') return '项目映射';
  return '审核闸门';
}

function decisionText(event: RunEvent): string {
  const explicit = textValue(event.payload.message);
  if (explicit) return explicit;
  const action = String(event.payload.action ?? '');
  return ACTION_LABELS[action] ?? '已处理';
}

function buildReviewRequests(events: RunEvent[]): ReviewRequest[] {
  const explicit = events.filter((event) => event.type === 'review_request');
  const source =
    explicit.length > 0
      ? explicit
      : events.filter((event) => event.type === 'gate_opened');
  const decisions = events.filter((event) => event.type === 'review_decision');
  const resolutions = events.filter((event) => event.type === 'gate_resolved');
  return source.map((event, index) => {
    const payload = event.payload ?? {};
    const gateSeq =
      typeof payload.gate_seq === 'number' ? payload.gate_seq : event.seq;
    const nextSeq = source[index + 1]?.seq ?? Number.POSITIVE_INFINITY;
    const direct = decisions.find(
      (candidate) => Number(candidate.payload.gate_seq) === gateSeq,
    );
    const fallback = resolutions.find(
      (candidate) => candidate.seq > event.seq && candidate.seq < nextSeq,
    );
    const decisionEvent = direct ?? fallback;
    return {
      event,
      gateSeq,
      payload,
      decision: decisionEvent
        ? { event: decisionEvent, text: decisionText(decisionEvent) }
        : undefined,
    };
  });
}

function planContentFor(review: ReviewRequest, events: RunEvent[]): string | null {
  const attemptId = textValue(review.payload.plan_attempt_id);
  const candidates = [...events]
    .reverse()
    .filter(
      (event) =>
        event.type === 'attempt_finished' &&
        event.payload.stage === 'plan' &&
        typeof event.payload.plan_content === 'string',
    );
  const planEvent = attemptId
    ? candidates.find(
        (event) => event.payload.attempt_id === attemptId,
      )
    : candidates[0];
  return typeof planEvent?.payload.plan_content === 'string'
    ? planEvent.payload.plan_content
    : null;
}

function retrySummaryFor(
  review: ReviewRequest,
  fallback: RunEvent | null,
): string {
  const explicit =
    textValue(review.payload.diff_summary) ??
    textValue(review.payload.failure_summary);
  if (explicit) return explicit;
  return fallback ? String(fallback.payload.reason ?? '') : '';
}

export function Chat({
  runId,
  status,
}: {
  runId: string;
  status?: string;
}) {
  const { events, connected, error } = useRunEvents(runId);
  const [draft, setDraft] = useState('');
  const [sending, setSending] = useState(false);
  const [sendError, setSendError] = useState<string | null>(null);
  const [acting, setActing] = useState<string | null>(null);
  const [stopRequested, setStopRequested] = useState(false);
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
  const reviewRequests = buildReviewRequests(events);
  const linkedDecisionSeqs = new Set(
    reviewRequests
      .map((review) => review.decision?.event.seq)
      .filter((seq): seq is number => typeof seq === 'number'),
  );
  const orphanDecisions = events.filter(
    (event) =>
      event.type === 'review_decision' && !linkedDecisionSeqs.has(event.seq),
  );
  const conversation: ConversationItem[] = [
    ...messages.map((event) => ({
      kind: 'message' as const,
      seq: event.seq,
      event,
    })),
    ...reviewRequests.map((review) => ({
      kind: 'review' as const,
      seq: review.event.seq,
      review,
    })),
    ...orphanDecisions.map((event) => ({
      kind: 'decision' as const,
      seq: event.seq,
      event,
    })),
  ].sort((left, right) => left.seq - right.seq);

  const lastGateOpened = latestEvent(events, 'gate_opened');
  const lastGateResolved = latestEvent(events, 'gate_resolved');
  const activeGate =
    lastGateOpened &&
    lastGateOpened.seq !== dismissedGate &&
    (!lastGateResolved || lastGateOpened.seq > lastGateResolved.seq)
      ? lastGateOpened
      : null;
  const activeReview = reviewRequests.find(
    (review) => review.gateSeq === activeGate?.seq && !review.decision,
  );
  const defaultRetryMode =
    textValue(activeReview?.payload.default_mode) ?? 'restart-clean';
  const failedEvent =
    latestEvent(events, 'attempt_finished')?.payload.accepted === false
      ? latestEvent(events, 'attempt_finished')
      : latestEvent(events, 'test_finished')?.payload.accepted === false
        ? latestEvent(events, 'test_finished')
        : null;
  const sessionFailed = latestEvent(events, 'session_failed');
  const actionFailed = latestEvent(events, 'action_failed');

  useEffect(() => {
    setRetryMode(defaultRetryMode);
  }, [defaultRetryMode]);

  async function act(
    action: RunAction,
    decision?: Record<string, unknown>,
  ): Promise<boolean> {
    setActing(action);
    setActionError(null);
    try {
      await postRunAction(
        runId,
        action,
        decision ?? (action === 'approve' ? { approved: true } : undefined),
      );
      if (activeGate) setDismissedGate(activeGate.seq);
      return true;
    } catch (err) {
      setActionError((err as Error).message);
      return false;
    } finally {
      setActing(null);
    }
  }

  async function stopRun() {
    const confirmed = window.confirm(
      `终止 run ${runId}？正在执行的 agent 会停止，未提交的改动会保留为证据。`,
    );
    if (!confirmed) return;
    setStopRequested(true);
    const ok = await act('stop');
    if (!ok) setStopRequested(false);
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
                    : status === 'stopping' ||
                        status === 'planned' ||
                        status === 'waiting_retry'
                      ? 'warning'
                      : 'accent'
                }
              >
                {statusLabel(status)}
              </Badge>
            ) : null}
          </div>
          <p className="mt-1 text-xs text-[var(--muted)]">
            {connected ? '实时会话' : error ?? '连接中'}
          </p>
        </div>
        <div className="flex gap-2">
          <Link
            className="inline-flex h-7 items-center rounded-lg border border-[var(--border)] bg-[var(--panel)] px-2 text-xs font-medium hover:bg-[var(--accent-soft)]"
            to={`/runs/${runId}`}
          >
            查看运行
          </Link>
          <Button
            size="sm"
            variant="danger"
            onClick={() => void stopRun()}
            disabled={
              status === 'done' ||
              status === 'blocked' ||
              status === 'stopping' ||
              acting !== null ||
              stopRequested
            }
          >
            {status === 'stopping' || stopRequested ? '正在停止…' : '终止'}
          </Button>
        </div>
      </CardHeader>
      <CardContent className="flex flex-1 flex-col gap-3 overflow-hidden">
        <div className="flex-1 space-y-3 overflow-auto pr-1">
          {conversation.length === 0 ? (
            <p className="text-sm text-[var(--muted)]">
              还没有对话。你可以直接问当前 run 的计划、改动、测试或 Jira
              回写情况。
            </p>
          ) : null}
          {conversation.map((item) => {
            if (item.kind === 'message') {
              const event = item.event;
              const mine = event.type === 'user_message';
              return (
                <div
                  key={`${event.seq}-${event.type}`}
                  className={`flex ${mine ? 'justify-end' : 'justify-start'}`}
                >
                  <div
                    className={`max-w-[85%] rounded-2xl px-3 py-2 text-sm ${
                      mine
                        ? 'whitespace-pre-wrap bg-[var(--accent)] text-white'
                        : 'border border-[var(--border)] bg-[#fafaf7]'
                    }`}
                  >
                    {mine ? (
                      messageText(event)
                    ) : (
                      <Markdown content={messageText(event)} emptyText="" />
                    )}
                    {!mine && event.payload.error ? (
                      <p className="mt-1 text-[11px] text-[var(--danger)]">
                        {String(event.payload.error)}
                      </p>
                    ) : null}
                  </div>
                </div>
              );
            }

            if (item.kind === 'decision') {
              return (
                <div
                  key={`${item.event.seq}-decision`}
                  className="flex justify-end"
                >
                  <div className="max-w-[85%] whitespace-pre-wrap rounded-2xl bg-[var(--accent)] px-3 py-2 text-sm text-white">
                    {decisionText(item.event)}
                  </div>
                </div>
              );
            }

            const review = item.review;
            const payload = review.payload;
            const gate = String(payload.gate ?? '');
            const isActionable =
              !review.decision &&
              review.gateSeq === activeGate?.seq &&
              dismissedGate !== activeGate?.seq;
            const planContent =
              gate === 'plan' ? planContentFor(review, events) : null;
            const summary =
              gate === 'retry' ? retrySummaryFor(review, failedEvent) : '';
            const retryModes = Array.isArray(payload.retry_modes)
              ? payload.retry_modes.map(String)
              : [];
            const nextLimits =
              payload.next_limits &&
              typeof payload.next_limits === 'object'
                ? (payload.next_limits as Record<string, unknown>)
                : {};
            const nextLimitText = Object.entries(nextLimits)
              .filter(([, value]) => value !== null && value !== undefined)
              .map(
                ([name, value]) =>
                  `${name}=${value === 0 ? '不限' : String(value)}`,
              )
              .join(' · ');
            const limitUsage = [
              `轮次 ${String(payload.turns ?? '—')}`,
              `工具 ${String(payload.tool_calls ?? '—')}`,
              `成本 ${String(payload.cost_usd ?? '—')}`,
              `累计 ${String(payload.cumulative_cost_usd ?? '—')}`,
            ].join(' · ');
            const canContinue = payload.can_continue !== false;
            const canRestart = payload.can_restart !== false;
            const summaryPreview = textValue(payload.summary_preview);
            const candidates = Array.isArray(payload.candidates)
              ? payload.candidates.filter(
                  (candidate): candidate is Record<string, unknown> =>
                    typeof candidate === 'object' && candidate !== null,
                )
              : [];
            return (
              <div
                key={`${review.event.seq}-review`}
                className="flex justify-start"
              >
                <div className="max-w-[90%] rounded-2xl border border-[var(--warning)] bg-[#fff8ec] p-3 text-sm">
                  <div className="flex items-center gap-2">
                    <Badge
                      tone={gate === 'retry' ? 'danger' : 'warning'}
                    >
                      {review.decision ? '已处理' : '等待审核'}
                    </Badge>
                    <span className="text-xs text-[var(--muted)]">
                      {reviewLabel(payload)}
                      {payload.stage
                        ? ` · ${stageLabel(String(payload.stage))}`
                        : ''}
                    </span>
                  </div>
                  <p className="mt-2 whitespace-pre-wrap font-medium">
                    {reviewMessage(payload)}
                  </p>
                  {summary ? (
                    <pre className="mt-2 max-h-56 overflow-auto whitespace-pre-wrap rounded-lg bg-white/70 p-3 text-xs leading-5">
                      {summary.slice(0, 3000)}
                    </pre>
                  ) : null}
                  {planContent ? (
                    <div className="mt-2 max-h-56 overflow-auto rounded-lg bg-white/70 p-3">
                      <Markdown
                        content={`${planContent.slice(0, 2500)}${
                          planContent.length > 2500
                            ? '\n\n…（完整计划见运行详情）'
                            : ''
                        }`}
                      />
                    </div>
                  ) : null}
                  {candidates.length > 0 ? (
                    <ul className="mt-2 list-inside list-disc text-xs text-[var(--muted)]">
                      {candidates.map((candidate) => (
                        <li key={String(candidate.project_id)}>
                          {String(candidate.project_id)}
                          {Array.isArray(candidate.components)
                            ? ` · ${candidate.components.join(', ')}`
                            : ''}
                        </li>
                      ))}
                    </ul>
                  ) : null}
                  {review.decision ? (
                    <p className="mt-2 text-xs text-[var(--muted)]">
                      人工操作：{review.decision.text}
                    </p>
                  ) : isActionable && gate === 'plan' ? (
                    <div className="mt-2 flex flex-wrap gap-2">
                      <Button
                        size="sm"
                        onClick={() => void act('approve')}
                        disabled={acting !== null}
                      >
                        批准计划
                      </Button>
                      <Button
                        size="sm"
                        variant="outline"
                        onClick={() => void act('reject')}
                        disabled={acting !== null}
                      >
                        拒绝
                      </Button>
                      <Link
                        className="inline-flex h-7 items-center px-2 text-xs text-[var(--accent)] hover:underline"
                        to={`/runs/${runId}`}
                      >
                        查看完整证据
                      </Link>
                    </div>
                  ) : isActionable && gate === 'limit' ? (
                    <>
                      <p className="mt-2 text-xs text-[var(--muted)]">
                        {limitUsage}
                      </p>
                      {nextLimitText ? (
                        <p className="mt-1 text-xs text-[var(--muted)]">
                          继续后的限额：{nextLimitText}
                        </p>
                      ) : null}
                      {summaryPreview ? (
                        <pre className="mt-2 max-h-56 overflow-auto whitespace-pre-wrap rounded-lg bg-white/70 p-3 text-xs leading-5">
                          {summaryPreview.slice(0, 3000)}
                        </pre>
                      ) : null}
                      <div className="mt-2 flex flex-wrap gap-2">
                        <Button
                          size="sm"
                          onClick={() => void act('limit-continue')}
                          disabled={acting !== null || !canContinue}
                        >
                          继续（保留会话）
                        </Button>
                        <Button
                          size="sm"
                          variant="outline"
                          onClick={() => void act('limit-restart')}
                          disabled={acting !== null || !canRestart}
                        >
                          总结后重启
                        </Button>
                        <Button
                          size="sm"
                          variant="danger"
                          onClick={() => void act('abort')}
                          disabled={acting !== null}
                        >
                          终止
                        </Button>
                      </div>
                      {!canContinue ? (
                        <p className="mt-2 text-xs text-[var(--warning)]">
                          当前无法恢复原 agent 会话（缺少 session id 或工作区），只能总结后重启或终止。
                        </p>
                      ) : null}
                    </>
                  ) : isActionable && gate === 'retry' ? (
                    <>
                      {retryModes.length > 1 ? (
                        <div className="mt-2 flex flex-wrap gap-3 text-xs">
                          {retryModes.map((mode) => (
                            <label key={mode} className="flex items-center gap-1">
                              <input
                                type="radio"
                                name={`retry-mode-${review.event.seq}`}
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
                          onClick={() =>
                            void act('retry', { mode: retryMode })
                          }
                          disabled={acting !== null}
                        >
                          重试
                        </Button>
                        <Button
                          size="sm"
                          variant="danger"
                          onClick={() => void act('abort')}
                          disabled={acting !== null}
                        >
                          终止
                        </Button>
                      </div>
                    </>
                  ) : !review.decision ? (
                    <p className="mt-2 text-xs text-[var(--muted)]">
                      {gate === 'plan' || gate === 'retry'
                        ? '当前已有更新的审核请求，请处理最新的消息。'
                        : '该审核请求需要在对应控制入口处理。'}
                    </p>
                  ) : null}
                </div>
              </div>
            );
          })}
          {status === 'starting' ? (
            <p className="text-sm text-[var(--accent)]">
              正在读取 Jira 并生成计划，计划完成后会在这里请求审批…
            </p>
          ) : null}
          {sessionFailed ? (
            <div className="rounded-xl border border-[var(--danger)] bg-[#fdecec] px-3 py-2 text-sm">
              <p className="font-medium text-[var(--danger)]">任务启动失败</p>
              <p className="mt-1 whitespace-pre-wrap">
                {String(sessionFailed.payload.reason ?? '')}
              </p>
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
              运行事件 ({timeline.length})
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
                        {stageLabel(event.stage)}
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

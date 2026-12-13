import type { RunEvent } from '../lib/api';
import { stageLabel } from '../lib/labels';
import { Badge } from './ui/badge';

const LABELS: Record<string, string> = {
  project_resolved: '项目定位',
  routing_resolved: '模型路由',
  attempt_started: '阶段开始',
  attempt_finished: '阶段结束',
  agent_started: 'Agent 启动',
  test_finished: '测试完成',
  jira_sync: 'Jira 回写',
  retrospect: '复盘',
  knowledge_retrieved: '知识检索',
  code_search: '代码检索',
  screenshots_captured: '截图证据',
  screenshot_failed: '截图失败',
  user_message: '人工消息',
  assistant_message: '助手回复',
  session_created: '任务创建',
  session_failed: '任务失败',
  gate_opened: '等待人工',
  gate_resolved: '人工已处理',
  limit_reached: '限额触发',
  run_stop_requested: '正在停止',
  run_stopped: '已停止',
  action_failed: '操作失败',
};

export function Timeline({ events }: { events: RunEvent[] }) {
  if (events.length === 0) {
    return <p className="text-sm text-[var(--muted)]">正在等待事件…</p>;
  }
  return (
    <ol className="space-y-2">
      {events.map((event) => (
        <li
          key={`${event.seq}-${event.type}`}
          className="flex items-start justify-between gap-3 border-b border-[var(--border)] pb-2 last:border-0"
        >
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <Badge
                tone={
                  (event.type === 'attempt_finished' ||
                    event.type === 'test_finished') &&
                  event.payload.accepted === false
                    ? 'danger'
                    : 'accent'
                }
              >
                {LABELS[event.type] ?? event.type}
              </Badge>
              {event.stage ? (
                <span className="text-xs text-[var(--muted)]">
                  {stageLabel(event.stage)}
                </span>
              ) : null}
            </div>
            <div className="mt-1 truncate text-xs text-[var(--muted)]">
              {event.attempt_id ?? ''}
              {event.payload.result_commit
                ? ` · ${String(event.payload.result_commit).slice(0, 8)}`
                : ''}
              {event.payload.reason ? ` · ${String(event.payload.reason)}` : ''}
            </div>
          </div>
          <time className="shrink-0 text-[11px] text-[var(--muted)]">
            {new Date(event.created_at).toLocaleTimeString('zh-CN', {
              hour12: false,
            })}
          </time>
        </li>
      ))}
    </ol>
  );
}

import { useQuery } from '@tanstack/react-query';
import { useEffect, useState } from 'react';

import { fetchPrompt, fetchPrompts } from '../lib/api';
import { stageLabel } from '../lib/labels';

export function PromptPanel({ runId }: { runId: string }) {
  const [attemptId, setAttemptId] = useState<string | null>(null);
  const { data: prompts = [] } = useQuery({
    queryKey: ['prompts', runId],
    queryFn: () => fetchPrompts(runId),
    retry: false,
  });
  useEffect(() => {
    if (attemptId || prompts.length === 0) return;
    const latestDev = [...prompts].reverse().find((item) => item.stage === 'dev');
    setAttemptId((latestDev ?? prompts[prompts.length - 1]).attempt_id);
  }, [attemptId, prompts]);
  const { data: detail } = useQuery({
    queryKey: ['prompt', runId, attemptId],
    queryFn: () => fetchPrompt(runId, attemptId as string),
    enabled: Boolean(attemptId),
    retry: false,
  });

  if (prompts.length === 0) {
    return (
      <p className="text-sm text-[var(--muted)]">
        这个 run 没有 prompt 快照。快照从本次功能上线后的新 attempt 开始记录；
        历史导入的 run 不在其中。
      </p>
    );
  }
  return (
    <div className="space-y-3 text-sm">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-xs text-[var(--muted)]">
          本地证据：原文只保存在 run 目录；Phoenix span 只记录 sha256。
        </p>
        <select
          className="h-8 rounded-lg border border-[var(--border)] bg-white px-2 text-xs"
          value={attemptId ?? ''}
          onChange={(event) => setAttemptId(event.target.value)}
        >
          {prompts.map((item) => (
            <option key={item.attempt_id} value={item.attempt_id}>
              {stageLabel(item.stage)} · {item.attempt_id}
            </option>
          ))}
        </select>
      </div>
      {detail ? (
        <>
          <div className="flex flex-wrap gap-2 text-xs text-[var(--muted)]">
            <span>阶段：{stageLabel(detail.stage)}</span>
            <span>模型：{detail.model ?? '—'}</span>
            <span>字符数：{detail.prompt_chars ?? '—'}</span>
            <span>版本：{detail.prompt_version ?? '—'}</span>
            <span>SHA256：{(detail.prompt_sha256 ?? '').slice(0, 12)}…</span>
          </div>
          <div>
            <p className="mb-1 text-xs font-medium">提示词</p>
            <pre className="max-h-72 overflow-auto whitespace-pre-wrap rounded-lg bg-[#fafaf7] p-3 text-xs leading-5">
              {detail.content}
            </pre>
          </div>
          {detail.diff ? (
            <div>
              <p className="mb-1 text-xs font-medium">
                与 {detail.previous_attempt_id} 的差异
              </p>
              <pre className="max-h-72 overflow-auto whitespace-pre-wrap rounded-lg bg-[#fafaf7] p-3 text-xs leading-5">
                {detail.diff.split('\n').map((line, index) => (
                  <div
                    key={`${index}-${line.slice(0, 8)}`}
                    className={
                      line.startsWith('+') && !line.startsWith('+++')
                        ? 'text-[var(--success)]'
                        : line.startsWith('-') && !line.startsWith('---')
                          ? 'text-[var(--danger)]'
                          : undefined
                    }
                  >
                    {line || ' '}
                  </div>
                ))}
              </pre>
            </div>
          ) : null}
        </>
      ) : (
        <p className="text-[var(--muted)]">正在加载提示词快照…</p>
      )}
    </div>
  );
}

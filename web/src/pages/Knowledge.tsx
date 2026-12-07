import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';

import { Badge } from '../components/ui/badge';
import { Button } from '../components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '../components/ui/card';
import {
  decideKnowledge,
  fetchKnowledge,
  type KnowledgeEntry,
} from '../lib/api';

type Filter = 'proposed' | 'accepted' | 'all';

export default function Knowledge() {
  const [filter, setFilter] = useState<Filter>('proposed');
  const queryClient = useQueryClient();
  const { data = [], isLoading, error } = useQuery({
    queryKey: ['knowledge', filter],
    queryFn: () => fetchKnowledge(filter === 'all' ? undefined : filter),
  });
  const decide = useMutation({
    mutationFn: ({
      entry,
      decision,
    }: {
      entry: KnowledgeEntry;
      decision: 'accept' | 'reject';
    }) => decideKnowledge(entry.id, decision),
    onSuccess: () =>
      queryClient.invalidateQueries({ queryKey: ['knowledge'] }),
  });

  if (isLoading) {
    return <p className="text-sm text-[var(--muted)]">Loading knowledge…</p>;
  }
  if (error) {
    return <p className="text-sm text-[var(--danger)]">{(error as Error).message}</p>;
  }

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-xl font-semibold tracking-tight">Knowledge</h1>
        <p className="text-sm text-[var(--muted)]">
          每次 run 的复盘会生成候选知识。只有你接受（accepted）的条目会进入后续
          plan 检索；系统不会自动改写。
        </p>
      </div>
      <div className="flex gap-2">
        {(['proposed', 'accepted', 'all'] as Filter[]).map((value) => (
          <button
            key={value}
            className={`rounded-lg px-3 py-1.5 text-sm ${
              filter === value
                ? 'bg-[var(--accent-soft)] text-[var(--accent)]'
                : 'text-[var(--muted)]'
            }`}
            onClick={() => setFilter(value)}
          >
            {value === 'proposed'
              ? '待审核'
              : value === 'accepted'
                ? '已接受'
                : '全部'}
          </button>
        ))}
      </div>
      {data.length === 0 ? (
        <Card>
          <CardContent className="py-8 text-sm text-[var(--muted)]">
            没有符合条件的知识条目。跑完一次 run 后，retrospect 会在这里生成候选。
          </CardContent>
        </Card>
      ) : null}
      <div className="grid gap-3">
        {data.map((entry) => (
          <Card key={entry.id}>
            <CardHeader className="flex-row items-start justify-between gap-3">
              <div className="min-w-0">
                <CardTitle className="text-sm">
                  #{entry.id} · {entry.project_id} · {entry.ticket_key ?? '—'}
                </CardTitle>
                <p className="mt-1 text-[11px] text-[var(--muted)]">
                  {entry.type} · confidence {entry.confidence.toFixed(2)} ·{' '}
                  {new Date(entry.created_at).toLocaleString()}
                </p>
              </div>
              <Badge
                tone={
                  entry.status === 'accepted'
                    ? 'accent'
                    : entry.status === 'rejected'
                      ? 'danger'
                      : 'warning'
                }
              >
                {entry.status}
              </Badge>
            </CardHeader>
            <CardContent className="space-y-3 text-sm">
              <p className="whitespace-pre-wrap">{entry.content}</p>
              <details className="text-xs text-[var(--muted)]">
                <summary className="cursor-pointer">Provenance</summary>
                <pre className="mt-1 max-h-48 overflow-auto whitespace-pre-wrap rounded-lg bg-[#fafaf7] p-2">
                  {JSON.stringify(entry.provenance, null, 2)}
                </pre>
              </details>
              {entry.status === 'proposed' ? (
                <div className="flex gap-2">
                  <Button
                    size="sm"
                    onClick={() =>
                      decide.mutate({ entry, decision: 'accept' })
                    }
                    disabled={decide.isPending}
                  >
                    接受
                  </Button>
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() =>
                      decide.mutate({ entry, decision: 'reject' })
                    }
                    disabled={decide.isPending}
                  >
                    拒绝
                  </Button>
                </div>
              ) : null}
            </CardContent>
          </Card>
        ))}
      </div>
    </div>
  );
}

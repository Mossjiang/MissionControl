import { Link } from 'react-router-dom';

import { Badge } from './ui/badge';
import { Card, CardContent, CardHeader, CardTitle } from './ui/card';
import type { RunSummary } from '../lib/api';
import { stageLabel, statusLabel } from '../lib/labels';

export function RunCard({ run }: { run: RunSummary }) {
  return (
    <Card className="transition-shadow hover:shadow-md">
      <CardHeader className="pb-1">
        <div className="flex items-start justify-between gap-2">
          <CardTitle className="text-[13px]">
            <Link
              className="hover:underline"
              to={`/sessions?run=${encodeURIComponent(run.run_id)}`}
            >
              {run.run_id}
            </Link>
          </CardTitle>
          {run.sensitive ? <Badge tone="danger">安全</Badge> : null}
        </div>
      </CardHeader>
      <CardContent className="space-y-2 text-xs text-[var(--muted)]">
        <div className="flex flex-wrap items-center gap-1.5">
          <Badge tone="accent">{statusLabel(run.status)}</Badge>
          {run.stage ? <span>{stageLabel(run.stage)}</span> : null}
          {run.template ? <span>{run.template}</span> : null}
        </div>
        <div className="flex items-center justify-between">
          <span>{run.attempts} 次尝试</span>
          <span>
            {new Date(run.updated_at).toLocaleTimeString('zh-CN', {
              hour12: false,
            })}
          </span>
        </div>
      </CardContent>
    </Card>
  );
}

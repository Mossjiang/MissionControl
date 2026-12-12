import DOMPurify from 'dompurify';
import { marked } from 'marked';
import { useMemo } from 'react';

import { cn } from '../lib/utils';

export function Markdown({
  content,
  className,
  emptyText = 'No content yet.',
}: {
  content: string | null | undefined;
  className?: string;
  emptyText?: string;
}) {
  const html = useMemo(() => {
    if (!content) return '';
    const rendered = marked.parse(content, {
      gfm: true,
      breaks: true,
      async: false,
    }) as string;
    return DOMPurify.sanitize(rendered, {
      USE_PROFILES: { html: true },
    });
  }, [content]);

  if (!content) {
    return <p className="text-sm text-[var(--muted)]">{emptyText}</p>;
  }

  return (
    <div
      className={cn('markdown-body', className)}
      dangerouslySetInnerHTML={{ __html: html }}
    />
  );
}

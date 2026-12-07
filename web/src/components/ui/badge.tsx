import type { HTMLAttributes } from 'react';

import { cn } from '../../lib/utils';

type BadgeTone = 'neutral' | 'accent' | 'success' | 'warning' | 'danger';

const tones: Record<BadgeTone, string> = {
  neutral: 'bg-[#f1f1ee] text-[#5f5f59]',
  accent: 'bg-[var(--accent-soft)] text-[var(--accent)]',
  success: 'bg-[#e8f7ef] text-[var(--success)]',
  warning: 'bg-[#fff4e5] text-[var(--warning)]',
  danger: 'bg-[#fdecec] text-[var(--danger)]',
};

export function Badge({
  className,
  tone = 'neutral',
  ...props
}: HTMLAttributes<HTMLSpanElement> & { tone?: BadgeTone }) {
  return (
    <span
      className={cn(
        'inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium',
        tones[tone],
        className,
      )}
      {...props}
    />
  );
}

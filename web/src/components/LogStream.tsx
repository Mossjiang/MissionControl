import type { RunEvent } from '../lib/api';

export function LogStream({ events }: { events: RunEvent[] }) {
  return (
    <pre className="max-h-80 overflow-auto rounded-lg bg-[#171714] p-3 text-[11px] leading-5 text-[#e8e8e2]">
      {events
        .map((event) => `${event.seq} ${event.created_at} ${event.type} ${JSON.stringify(event.payload)}`)
        .join('\n')}
    </pre>
  );
}

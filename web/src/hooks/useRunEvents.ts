import { useEffect, useState } from 'react';

import { runEventsUrl, type RunEvent } from '../lib/api';

const EVENT_TYPES = [
  'project_resolved',
  'routing_resolved',
  'attempt_started',
  'attempt_finished',
  'test_finished',
  'jira_sync',
  'retrospect',
  'knowledge_retrieved',
  'screenshots_captured',
  'screenshot_failed',
  'user_message',
  'assistant_message',
  'session_created',
  'session_failed',
  'gate_opened',
  'gate_resolved',
  'review_request',
  'review_decision',
  'action_failed',
];

export function useRunEvents(runId: string) {
  const [events, setEvents] = useState<RunEvent[]>([]);
  const [connected, setConnected] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!runId) return;
    const source = new EventSource(runEventsUrl(runId));
    const handle = (message: MessageEvent) => {
      try {
        const event = JSON.parse(message.data) as RunEvent;
        setEvents((previous) =>
          previous.some((item) => item.seq === event.seq)
            ? previous
            : [...previous, event],
        );
      } catch {
        setError('invalid event payload');
      }
    };
    for (const type of EVENT_TYPES) {
      source.addEventListener(type, handle as EventListener);
    }
    source.onopen = () => {
      setConnected(true);
      setError(null);
    };
    source.onerror = () => {
      setConnected(false);
      setError('event stream disconnected');
    };
    return () => source.close();
  }, [runId]);

  return { events, connected, error };
}

import { useEffect, useState } from 'react';

import { runEventsUrl, type RunEvent } from '../lib/api';

const EVENT_TYPES = [
  'project_resolved',
  'routing_resolved',
  'attempt_started',
  'attempt_finished',
  'agent_started',
  'test_finished',
  'jira_sync',
  'retrospect',
  'knowledge_retrieved',
  'code_search',
  'screenshots_captured',
  'screenshot_failed',
  'user_message',
  'assistant_message',
  'session_created',
  'session_failed',
  'gate_opened',
  'gate_resolved',
  'limit_reached',
  'review_request',
  'review_decision',
  'action_failed',
  'run_stop_requested',
  'run_stopped',
];

export function useRunEvents(runId: string) {
  const [events, setEvents] = useState<RunEvent[]>([]);
  const [connected, setConnected] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!runId) return;
    let active = true;
    setEvents([]);
    setConnected(false);
    setError(null);
    const source = new EventSource(runEventsUrl(runId));
    const handle = (message: MessageEvent) => {
      if (!active) return;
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
      if (!active) return;
      setConnected(true);
      setError(null);
    };
    source.onerror = () => {
      if (!active) return;
      setConnected(false);
      setError('event stream disconnected');
    };
    return () => {
      active = false;
      source.close();
    };
  }, [runId]);

  return { events, connected, error };
}

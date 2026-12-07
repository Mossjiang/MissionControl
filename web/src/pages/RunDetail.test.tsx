import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { vi } from 'vitest';

import RunDetail from './RunDetail';

const run = {
  run_id: 'DEMO-1',
  status: 'waiting_retry',
  stage: 'dev',
  template: 'standard',
  sensitive: false,
  updated_at: '2026-12-07T00:00:00Z',
  attempts: 1,
  last_event_type: 'attempt_started',
};

const api = vi.hoisted(() => ({
  fetchRun: vi.fn(),
  fetchScorecard: vi.fn(),
  fetchPrompts: vi.fn(),
  fetchPrompt: vi.fn(),
  postRunAction: vi.fn(),
}));

vi.mock('../lib/api', () => ({
  fetchRun: api.fetchRun,
  fetchScorecard: api.fetchScorecard,
  fetchPrompts: api.fetchPrompts,
  fetchPrompt: api.fetchPrompt,
  postRunAction: api.postRunAction,
  runEventsUrl: () => '/events',
}));

vi.mock('../components/RunGraph', () => ({
  RunGraph: () => <div>Execution graph body</div>,
}));

class FakeEventSource {
  static instances: FakeEventSource[] = [];
  listeners = new Map<string, EventListener>();
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;

  constructor(_url?: string) {
    FakeEventSource.instances.push(this);
  }

  addEventListener(type: string, listener: EventListener) {
    this.listeners.set(type, listener);
  }

  close() {}
}

test('renders run detail and links to the session gate', async () => {
  api.fetchRun.mockResolvedValue(run);
  api.fetchScorecard.mockResolvedValue({ available: false, run_id: 'DEMO-1' });
  api.fetchPrompts.mockResolvedValue([]);
  vi.stubGlobal('EventSource', FakeEventSource);
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });

  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={['/runs/DEMO-1']}>
        <Routes>
          <Route path="/runs/:runId" element={<RunDetail />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );

  expect(await screen.findByText('DEMO-1')).toBeInTheDocument();
  expect(screen.getByText('Execution graph')).toBeInTheDocument();
  expect(screen.getByText('Execution graph body')).toBeInTheDocument();
  expect(screen.getByText('Stage timeline')).toBeInTheDocument();
  expect(screen.getByText('Raw event log')).toBeInTheDocument();
  expect(screen.getByText('Human gate')).toBeInTheDocument();
  expect(screen.getByText(/等待 retry gate/)).toBeInTheDocument();

  const link = screen.getByRole('link', { name: '在 Session 中处理' });
  expect(link).toHaveAttribute('href', '/sessions?run=DEMO-1');
});

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { vi } from 'vitest';

import Board from './Board';
import type { RunSummary } from '../lib/api';

const runs: RunSummary[] = [
  {
    run_id: 'DEMO-1',
    status: 'in_progress',
    stage: 'dev',
    template: 'standard',
    sensitive: false,
    updated_at: '2026-12-07T00:00:00Z',
    attempts: 1,
    last_event_type: 'attempt_started',
    project_id: 'DEMO_PROJECT',
  },
  {
    run_id: 'DEMO-2',
    status: 'waiting_retry',
    stage: 'dev',
    template: 'standard',
    sensitive: true,
    updated_at: '2026-12-07T00:00:00Z',
    attempts: 2,
    last_event_type: 'attempt_finished',
  },
];

vi.mock('../lib/api', () => ({
  fetchRuns: vi.fn(async () => runs),
  startRun: vi.fn(async () => ({
    run_id: 'DEMO-101',
    status: 'routed',
    interrupt: [],
  })),
}));

test('groups runs into board columns', async () => {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <Board />
      </MemoryRouter>
    </QueryClientProvider>,
  );

  expect(await screen.findByText('DEMO-1')).toBeInTheDocument();
  expect(screen.getByText('DEMO-2')).toBeInTheDocument();
  expect(screen.getByRole('heading', { name: '进行中' })).toBeInTheDocument();
  expect(screen.getByRole('heading', { name: '阻塞' })).toBeInTheDocument();
  expect(screen.getByText('安全')).toBeInTheDocument();
  expect(screen.getByText('DEMO_PROJECT')).toBeInTheDocument();
  expect(screen.getByText('未定位项目')).toBeInTheDocument();
  expect(screen.getByRole('link', { name: '新建任务' })).toBeInTheDocument();
  expect(
    screen.queryByRole('button', { name: '启动任务' }),
  ).not.toBeInTheDocument();
});

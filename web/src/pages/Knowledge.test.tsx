import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { vi } from 'vitest';

import Knowledge from './Knowledge';

const api = vi.hoisted(() => ({
  fetchKnowledge: vi.fn(),
  decideKnowledge: vi.fn(),
}));

vi.mock('../lib/api', () => ({
  fetchKnowledge: api.fetchKnowledge,
  decideKnowledge: api.decideKnowledge,
}));

test('lists proposed knowledge and accepts an entry', async () => {
  api.fetchKnowledge.mockResolvedValue([
    {
      id: 7,
      project_id: 'DEMO_PROJECT',
      run_id: 'DEMO-1',
      ticket_key: 'DEMO-1',
      type: 'retrospect',
      content: '修改入库单后必须构建 DemoApp.Web。',
      status: 'proposed',
      confidence: 0.5,
      provenance: { run_id: 'DEMO-1' },
      created_at: '2026-12-07T00:00:00Z',
      updated_at: '2026-12-07T00:00:00Z',
    },
  ]);
  api.decideKnowledge.mockResolvedValue({ id: 7, status: 'accepted' });
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });

  render(
    <QueryClientProvider client={client}>
      <Knowledge />
    </QueryClientProvider>,
  );

  expect(
    await screen.findByText(/修改入库单后必须构建 DemoApp.Web/),
  ).toBeInTheDocument();
  expect(screen.getByText(/置信度 0.50/)).toBeInTheDocument();
  expect(screen.getByText('来源')).toBeInTheDocument();
  expect(screen.getAllByText('待审核').length).toBeGreaterThan(0);
  fireEvent.click(screen.getByRole('button', { name: '接受' }));

  await waitFor(() =>
    expect(api.decideKnowledge).toHaveBeenCalledWith(7, 'accept'),
  );
});

import { render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { vi } from 'vitest';

import { RunGraph } from './RunGraph';
import type { RunEvent, RunSummary } from '../lib/api';

const mermaid = vi.hoisted(() => ({
  initialize: vi.fn(),
  render: vi.fn(async (_id: string, source: string) => ({
    svg: `<svg data-has-approve="${source.includes('approve')}"></svg>`,
  })),
}));

vi.mock('mermaid', () => ({ default: mermaid }));

const runId = 'DEMO-1';

function event(
  seq: number,
  type: string,
  payload: Record<string, unknown>,
  stage: string | null = null,
): RunEvent {
  return {
    id: seq,
    run_id: runId,
    seq,
    type,
    stage,
    attempt_id: null,
    payload,
    created_at: '2026-12-07T00:00:00Z',
  };
}

const baseEvents = [
  event(1, 'project_resolved', { summary: 'live ticket' }),
  event(2, 'routing_resolved', { template: 'security', all_internal: true }),
  event(
    3,
    'attempt_finished',
    {
      stage: 'plan',
      attempt_id: 'plan-a',
      accepted: true,
      reason: 'plan ready',
    },
    'plan',
  ),
];
const planned: RunSummary = {
  run_id: runId,
  status: 'planned',
  stage: 'plan',
  template: 'security',
  sensitive: true,
  updated_at: '',
  attempts: 1,
  last_event_type: 'attempt_finished',
};

test('re-renders the mermaid source when a gate event arrives', async () => {
  const { rerender } = render(
    <MemoryRouter>
      <RunGraph events={baseEvents} summary={planned} />
    </MemoryRouter>,
  );

  await waitFor(() => expect(mermaid.render).toHaveBeenCalled());
  expect(
    mermaid.render.mock.calls.some(([, source]) => source.includes('approve')),
  ).toBe(false);

  rerender(
    <MemoryRouter>
      <RunGraph
        events={[
          ...baseEvents,
          event(4, 'gate_opened', { gate: 'plan', stage: 'plan' }, 'plan'),
          event(5, 'gate_resolved', { action: 'approve', approved: true }, 'plan'),
          event(
            6,
            'attempt_started',
            { stage: 'dev', attempt_id: 'dev-a' },
            'dev',
          ),
        ]}
        summary={{
          ...planned,
          status: 'in_progress',
          stage: 'dev',
          attempts: 2,
        }}
      />
    </MemoryRouter>,
  );

  await waitFor(() =>
    expect(
      mermaid.render.mock.calls.some(([, source]) => source.includes('approve')),
    ).toBe(true),
  );
});

test('falls back to source when mermaid render fails', async () => {
  mermaid.render.mockRejectedValueOnce(new Error('bad syntax'));
  render(
    <MemoryRouter>
      <RunGraph events={baseEvents} summary={planned} />
    </MemoryRouter>,
  );

  expect(
    await screen.findByText(/图渲染失败，已回退到源码视图/),
  ).toBeInTheDocument();
  expect(screen.getByText('查看 Mermaid 源码')).toBeInTheDocument();
});

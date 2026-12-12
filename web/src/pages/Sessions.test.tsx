import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { vi } from 'vitest';

import Sessions from './Sessions';

const api = vi.hoisted(() => ({
  fetchRuns: vi.fn(),
  postRunAction: vi.fn(),
  sendMessage: vi.fn(),
  startRun: vi.fn(),
}));

vi.mock('../lib/api', () => ({
  fetchRuns: api.fetchRuns,
  postRunAction: api.postRunAction,
  sendMessage: api.sendMessage,
  startRun: api.startRun,
  runEventsUrl: () => '/events',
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
  emit(type: string, payload: Record<string, unknown>) {
    const listener = this.listeners.get(type);
    listener?.({ data: JSON.stringify(payload) } as MessageEvent);
  }
  close() {}
}

test('lists active sessions and terminates one', async () => {
  api.fetchRuns.mockResolvedValue([
    {
      run_id: 'DEMO-1',
      status: 'in_progress',
      stage: 'dev',
      template: 'standard',
      sensitive: false,
      updated_at: '2026-12-07T00:00:00Z',
      attempts: 1,
      last_event_type: 'attempt_started',
    },
  ]);
  api.postRunAction.mockResolvedValue({
    run_id: 'DEMO-1',
    action: 'abort',
    accepted: true,
  });
  api.sendMessage.mockResolvedValue({
    run_id: 'DEMO-1',
    reply: 'ok',
    status: 'success',
    error: null,
  });
  vi.stubGlobal('EventSource', FakeEventSource);
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });

  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <Sessions />
      </MemoryRouter>
    </QueryClientProvider>,
  );

  expect(await screen.findByText('DEMO-1')).toBeInTheDocument();
  fireEvent.click(screen.getByText('DEMO-1'));
  expect(screen.getByText('Terminate')).toBeInTheDocument();
  fireEvent.click(screen.getByText('Terminate'));

  await waitFor(() =>
    expect(api.postRunAction).toHaveBeenCalledWith('DEMO-1', 'abort'),
  );

  fireEvent.change(
    screen.getByPlaceholderText('问关于这个 run 的问题，或请 agent 解释下一步…'),
    {
      target: { value: '测试通过了吗？' },
    },
  );
  fireEvent.click(screen.getByRole('button', { name: '发送' }));

  await waitFor(() =>
    expect(api.sendMessage).toHaveBeenCalledWith('DEMO-1', '测试通过了吗？'),
  );
});

test('renders a plan gate in the session and approves it', async () => {
  FakeEventSource.instances = [];
  api.fetchRuns.mockResolvedValue([
    {
      run_id: 'DEMO-2',
      status: 'planned',
      stage: 'plan',
      template: 'security',
      sensitive: true,
      updated_at: '2026-12-07T00:00:00Z',
      attempts: 1,
      last_event_type: 'gate_opened',
    },
  ]);
  api.postRunAction.mockResolvedValue({
    run_id: 'DEMO-2',
    action: 'approve',
    accepted: true,
  });
  vi.stubGlobal('EventSource', FakeEventSource);
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });

  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <Sessions />
      </MemoryRouter>
    </QueryClientProvider>,
  );

  fireEvent.click(await screen.findByText('DEMO-2'));
  const source = FakeEventSource.instances.at(-1);
  expect(source).toBeDefined();
  act(() => {
    source?.emit('attempt_finished', {
      seq: 3,
      type: 'attempt_finished',
      stage: 'plan',
      payload: {
        stage: 'plan',
        accepted: true,
        plan_content: '# Plan\n\n修改入库单页面。',
      },
    });
    source?.emit('gate_opened', {
      seq: 4,
      type: 'gate_opened',
      stage: 'plan',
      payload: { gate: 'plan', stage: 'plan' },
    });
  });

  expect(await screen.findByText('计划已就绪，批准后进入 dev。')).toBeInTheDocument();
  expect(
    await screen.findByRole('heading', { name: 'Plan' }),
  ).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Approve plan' }));

  await waitFor(() =>
    expect(api.postRunAction).toHaveBeenCalledWith('DEMO-2', 'approve', {
      approved: true,
    }),
  );
});

test('renders review requests and human decisions as session messages', async () => {
  FakeEventSource.instances = [];
  api.fetchRuns.mockResolvedValue([
    {
      run_id: 'DEMO-3',
      status: 'waiting_retry',
      stage: 'dev',
      template: 'standard',
      sensitive: false,
      updated_at: '2026-12-07T00:00:00Z',
      attempts: 2,
      last_event_type: 'review_decision',
    },
  ]);
  api.postRunAction.mockResolvedValue({
    run_id: 'DEMO-3',
    action: 'retry',
    accepted: true,
  });
  vi.stubGlobal('EventSource', FakeEventSource);
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });

  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <Sessions />
      </MemoryRouter>
    </QueryClientProvider>,
  );

  fireEvent.click(await screen.findByText('DEMO-3'));
  const source = FakeEventSource.instances.at(-1);
  act(() => {
    source?.emit('review_request', {
      seq: 5,
      type: 'review_request',
      stage: 'dev',
      payload: {
        message: 'dev 阶段失败，等待人工决定。',
        gate: 'retry',
        stage: 'dev',
        gate_seq: 4,
        retry_modes: ['continue-from-patch', 'restart-clean'],
      },
    });
    source?.emit('review_decision', {
      seq: 6,
      type: 'review_decision',
      stage: 'dev',
      payload: {
        message: '人工要求重试（continue-from-patch）。',
        action: 'retry',
        gate_seq: 4,
      },
    });
  });

  expect(await screen.findByText('dev 阶段失败，等待人工决定。')).toBeInTheDocument();
  expect(screen.getByText('人工操作：人工要求重试（continue-from-patch）。')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Retry' })).not.toBeInTheDocument();
});

test('refreshes the right-hand session when switching runs', async () => {
  FakeEventSource.instances = [];
  api.fetchRuns.mockResolvedValue([
    {
      run_id: 'DEMO-1',
      status: 'in_progress',
      stage: 'dev',
      template: 'standard',
      sensitive: false,
      updated_at: '2026-12-07T00:00:00Z',
      attempts: 1,
      last_event_type: 'attempt_started',
    },
    {
      run_id: 'DEMO-2',
      status: 'in_progress',
      stage: 'plan',
      template: 'standard',
      sensitive: false,
      updated_at: '2026-12-07T00:00:00Z',
      attempts: 1,
      last_event_type: 'attempt_started',
    },
  ]);
  vi.stubGlobal('EventSource', FakeEventSource);
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });

  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <Sessions />
      </MemoryRouter>
    </QueryClientProvider>,
  );

  fireEvent.click(await screen.findByText('DEMO-1'));
  const firstSource = FakeEventSource.instances.at(-1);
  act(() => {
    firstSource?.emit('user_message', {
      seq: 1,
      type: 'user_message',
      payload: { message: 'first session event' },
    });
  });
  expect(await screen.findByText('first session event')).toBeInTheDocument();

  fireEvent.click(screen.getAllByText('DEMO-2')[0]);
  await waitFor(() => expect(FakeEventSource.instances.length).toBeGreaterThan(1));
  const secondSource = FakeEventSource.instances.at(-1);
  act(() => {
    secondSource?.emit('user_message', {
      seq: 1,
      type: 'user_message',
      payload: { message: 'second session event' },
    });
  });

  expect(await screen.findByText('second session event')).toBeInTheDocument();
  expect(screen.queryByText('first session event')).not.toBeInTheDocument();
});

test('filters sessions by task key', async () => {
  FakeEventSource.instances = [];
  api.fetchRuns.mockResolvedValue([
    {
      run_id: 'DEMO-1',
      status: 'in_progress',
      stage: 'dev',
      template: 'standard',
      sensitive: false,
      updated_at: '2026-12-07T00:00:00Z',
      attempts: 1,
      last_event_type: 'attempt_started',
    },
    {
      run_id: 'DEMO-2',
      status: 'in_progress',
      stage: 'plan',
      template: 'standard',
      sensitive: false,
      updated_at: '2026-12-07T00:00:00Z',
      attempts: 1,
      last_event_type: 'attempt_started',
    },
  ]);
  vi.stubGlobal('EventSource', FakeEventSource);
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });

  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <Sessions />
      </MemoryRouter>
    </QueryClientProvider>,
  );

  expect(await screen.findByText('DEMO-1')).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText('按任务号过滤'), {
    target: { value: 'DEMO-2' },
  });

  expect(screen.queryByText('DEMO-1')).not.toBeInTheDocument();
  expect(screen.getByText('DEMO-2')).toBeInTheDocument();
});

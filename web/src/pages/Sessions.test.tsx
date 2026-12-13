import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { vi } from 'vitest';

import Sessions from './Sessions';

const api = vi.hoisted(() => ({
  fetchRuns: vi.fn(),
  fetchRoutingOptions: vi.fn(),
  postRunAction: vi.fn(),
  sendMessage: vi.fn(),
  startRun: vi.fn(),
}));

vi.mock('../lib/api', () => ({
  fetchRuns: api.fetchRuns,
  fetchRoutingOptions: api.fetchRoutingOptions,
  postRunAction: api.postRunAction,
  sendMessage: api.sendMessage,
  startRun: api.startRun,
  runEventsUrl: () => '/events',
}));

api.fetchRoutingOptions.mockResolvedValue({
  agents: ['claude-code', 'dsh'],
  templates: [
    {
      name: 'standard',
      sensitivity: 'standard',
      internal_only: false,
      orchestrator: {},
      stages: {
        plan: { agent: 'claude-code', model: 'ANTHROPIC_MODEL', provider: 'anthropic', internal: false },
        dev: { agent: 'claude-code', model: 'ANTHROPIC_MODEL', provider: 'anthropic', internal: false },
        test: { agent: 'claude-code', model: 'ANTHROPIC_MODEL', provider: 'anthropic', internal: false },
      },
    },
    {
      name: 'security',
      sensitivity: 'internal-only',
      internal_only: true,
      orchestrator: {},
      stages: {
        plan: { agent: 'claude-code', model: 'INTERNAL_ANTHROPIC_MODEL', provider: 'internal-anthropic', internal: true },
        dev: { agent: 'claude-code', model: 'INTERNAL_ANTHROPIC_MODEL', provider: 'internal-anthropic', internal: true },
        test: { agent: 'claude-code', model: 'INTERNAL_ANTHROPIC_MODEL', provider: 'internal-anthropic', internal: true },
      },
    },
  ],
});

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
      project_id: 'DEMO_PROJECT',
    },
  ]);
  api.postRunAction.mockResolvedValue({
    run_id: 'DEMO-1',
    action: 'stop',
    accepted: true,
  });
  api.sendMessage.mockResolvedValue({
    run_id: 'DEMO-1',
    reply: 'ok',
    status: 'success',
    error: null,
  });
  vi.stubGlobal('EventSource', FakeEventSource);
  const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(true);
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
  expect(screen.getByText('DEMO_PROJECT')).toBeInTheDocument();
  fireEvent.click(screen.getByText('DEMO-1'));
  expect(screen.getByText('终止')).toBeInTheDocument();
  fireEvent.click(screen.getByText('终止'));

  await waitFor(() =>
    expect(api.postRunAction).toHaveBeenCalledWith(
      'DEMO-1',
      'stop',
      undefined,
    ),
  );
  expect(confirmSpy).toHaveBeenCalled();
  confirmSpy.mockRestore();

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

test('disables terminate while a run is stopping', async () => {
  FakeEventSource.instances = [];
  api.fetchRuns.mockResolvedValue([
    {
      run_id: 'DEMO-STOP',
      status: 'stopping',
      stage: 'plan',
      template: 'standard',
      sensitive: false,
      updated_at: '2026-12-13T00:00:00Z',
      attempts: 1,
      last_event_type: 'run_stop_requested',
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

  fireEvent.click(await screen.findByText('DEMO-STOP'));
  const button = screen.getByRole('button', { name: '正在停止…' });
  expect(button).toBeDisabled();
});

test('surfaces a stop failure in the session', async () => {
  FakeEventSource.instances = [];
  api.fetchRuns.mockResolvedValue([
    {
      run_id: 'DEMO-FAIL',
      status: 'in_progress',
      stage: 'plan',
      template: 'standard',
      sensitive: false,
      updated_at: '2026-12-13T00:00:00Z',
      attempts: 1,
      last_event_type: 'attempt_started',
    },
  ]);
  api.postRunAction.mockRejectedValue(new Error('run is not running'));
  vi.stubGlobal('EventSource', FakeEventSource);
  vi.spyOn(window, 'confirm').mockReturnValue(true);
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

  fireEvent.click(await screen.findByText('DEMO-FAIL'));
  fireEvent.click(screen.getByText('终止'));

  expect(await screen.findByText('run is not running')).toBeInTheDocument();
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
  fireEvent.click(screen.getByRole('button', { name: '批准计划' }));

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
  expect(screen.queryByRole('button', { name: '重试' })).not.toBeInTheDocument();
});

test('renders a limit gate with continue, restart, and terminate', async () => {
  FakeEventSource.instances = [];
  api.fetchRuns.mockResolvedValue([
    {
      run_id: 'DEMO-4',
      status: 'waiting_limit',
      stage: 'plan',
      template: 'standard',
      sensitive: false,
      updated_at: '2026-12-07T00:00:00Z',
      attempts: 1,
      last_event_type: 'gate_opened',
    },
  ]);
  api.postRunAction.mockResolvedValue({
    run_id: 'DEMO-4',
    action: 'limit-continue',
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

  fireEvent.click(await screen.findByText('DEMO-4'));
  const source = FakeEventSource.instances.at(-1);
  act(() => {
    source?.emit('gate_opened', {
      seq: 4,
      type: 'gate_opened',
      stage: 'plan',
      payload: { gate: 'limit', stage: 'plan' },
    });
    source?.emit('review_request', {
      seq: 5,
      type: 'review_request',
      stage: 'plan',
      payload: {
        message: '阶段 plan 达到 budget 限额。',
        gate: 'limit',
        stage: 'plan',
        gate_seq: 4,
        limit_kind: 'budget',
        turns: 100,
        tool_calls: 100,
        cost_usd: 5.126,
        cumulative_cost_usd: 5.126,
        can_continue: true,
        can_restart: true,
        next_limits: { max_budget_usd: 5 },
        summary_preview: '## Last agent output\nplan draft',
      },
    });
  });

  expect(await screen.findByText('阶段 plan 达到 budget 限额。')).toBeInTheDocument();
  expect(screen.getByText(/继续后的限额/)).toBeInTheDocument();
  expect(screen.getByText(/plan draft/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '继续（保留会话）' }));

  await waitFor(() =>
    expect(api.postRunAction).toHaveBeenCalledWith(
      'DEMO-4',
      'limit-continue',
      undefined,
    ),
  );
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

test('creates a session with template and stage routing overrides', async () => {
  FakeEventSource.instances = [];
  api.fetchRuns.mockResolvedValue([]);
  api.startRun.mockResolvedValue({
    run_id: 'DEMO-9',
    status: 'starting',
    interrupt: [],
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

  fireEvent.click(
    await screen.findByRole('button', { name: '新建任务' }),
  );
  fireEvent.change(screen.getByPlaceholderText('DEMO-101'), {
    target: { value: 'DEMO-9' },
  });
  fireEvent.change(screen.getByLabelText('模板'), {
    target: { value: 'security' },
  });
  fireEvent.change(screen.getByLabelText('plan agent'), {
    target: { value: 'claude-code' },
  });
  fireEvent.change(screen.getByLabelText('plan model'), {
    target: { value: 'internal-model' },
  });
  fireEvent.click(screen.getByRole('button', { name: '创建任务' }));

  await waitFor(() =>
    expect(api.startRun).toHaveBeenCalledWith('DEMO-9', {
      template: 'security',
      stage_overrides: {
        plan: { agent: 'claude-code', model: 'internal-model' },
      },
    }),
  );
});

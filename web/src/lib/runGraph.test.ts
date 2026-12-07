import { buildRunGraph } from './runGraph';
import type { RunEvent, RunSummary } from './api';

const RUN_ID = 'DEMO-101';

function event(
  seq: number,
  type: string,
  payload: Record<string, unknown> = {},
  stage: string | null = null,
  attemptId: string | null = null,
): RunEvent {
  return {
    id: seq,
    run_id: RUN_ID,
    seq,
    type,
    stage,
    attempt_id: attemptId,
    payload,
    created_at: '2026-12-07T00:00:00Z',
  };
}

function summary(overrides: Partial<RunSummary> = {}): RunSummary {
  return {
    run_id: RUN_ID,
    status: 'done',
    stage: 'test',
    template: 'security',
    sensitive: true,
    updated_at: '2026-12-07T00:00:00Z',
    attempts: 2,
    last_event_type: 'retrospect',
    ...overrides,
  };
}

function erpbEvents(): RunEvent[] {
  return [
    event(1, 'project_resolved', {
      summary: 'ERP入库单项目归属修改问题',
      labels: ['安全'],
    }),
    event(2, 'routing_resolved', {
      template: 'security',
      sensitive: true,
      all_internal: true,
    }),
    event(3, 'attempt_finished', {
      stage: 'plan',
      attempt_id: 'plan-reuse-423e9fc5',
      accepted: true,
      reason: 'reused existing plan.md',
      plan_content: 'x'.repeat(11932),
    }, 'plan', 'plan-reuse-423e9fc5'),
    event(4, 'attempt_started', {
      stage: 'dev',
      attempt_id: 'dev-30829157',
      base_commit: 'ab4f14d',
    }, 'dev', 'dev-30829157'),
    event(5, 'attempt_finished', {
      stage: 'dev',
      attempt_id: 'dev-30829157',
      accepted: true,
      reason: 'reused existing dev workspace',
      result_commit: '65ce752ef43c2c0c05a6f0bbe73a8e16fea4fec8',
    }, 'dev', 'dev-30829157'),
    event(6, 'test_finished', {
      attempt_id: 'test-618b9367',
      accepted: false,
      reason: 'required check failed: web:web',
    }, 'test', 'test-618b9367'),
    event(7, 'test_finished', {
      attempt_id: 'test-b184ba6e',
      accepted: true,
      reason: 'all required checks passed',
    }, 'test', 'test-b184ba6e'),
    event(8, 'jira_sync', {
      status: 'jira_done',
      comment_id: '51601',
      errors: [],
      transition: { transition: { name: '解决问题' } },
    }),
    event(9, 'retrospect', { knowledge_count: 0 }),
  ];
}

function ids(model: ReturnType<typeof buildRunGraph>): string[] {
  return model.nodes.map((node) => node.id);
}

test('renders the DEMO-101 actual path with inferred legacy gates', () => {
  const model = buildRunGraph(erpbEvents(), summary());

  expect(model.known).toBe(true);
  expect(ids(model)).toEqual(
    expect.arrayContaining([
      'N_INGEST',
      'N_ROUTE',
      'N_PLAN',
      'N_PLAN_A1',
      'N_GATE_PLAN_INFERRED',
      'N_DEV',
      'N_DEV_A1',
      'N_TEST',
      'N_TEST_A1',
      'N_TEST_A2',
      'N_JIRA',
      'N_RETRO',
      'N_DONE',
    ]),
  );
  expect(model.source).toContain('plan-reuse-423e9fc5');
  expect(model.source).toContain('reused existing plan.md');
  expect(model.source).toContain('65ce752');
  expect(model.source).toContain('test-618b9367');
  expect(model.source).toContain('test-b184ba6e');
  expect(model.source).toContain('FAIL');
  expect(model.source).toContain('51601');
  expect(model.source).toContain('approve (inferred)');
  expect(model.source).toContain('retry (inferred)');
  expect(model.source).toContain('N_GATE_PLAN_INFERRED{"gate_plan');
  expect(model.source).toContain('done');

  const planGate = model.nodes.find((node) => node.id === 'N_GATE_PLAN_INFERRED');
  expect(planGate?.inferred).toBe(true);
  const planGateAction = planGate?.action;
  expect(planGateAction?.kind).toBe('navigate');
  if (planGateAction?.kind === 'navigate') {
    expect(planGateAction.to).toBe('/sessions?run=DEMO-101');
  }

  const testGate = model.nodes.find(
    (node) => node.kind === 'gate' && node.label.includes('gate_retry'),
  );
  expect(testGate?.inferred).toBe(true);
  expect(
    model.edges.some(
      (edge) =>
        edge.from === 'N_TEST_A1' &&
        edge.to === testGate?.id &&
        edge.label === undefined,
    ),
  ).toBe(true);
  expect(
    model.edges.some(
      (edge) => edge.from === testGate?.id && edge.to === 'N_TEST' && edge.label === 'retry',
    ),
  ).toBe(true);
});

test('uses explicit gate events when present', () => {
  const events = [
    event(1, 'project_resolved', { summary: 'live ticket' }),
    event(2, 'routing_resolved', { template: 'security', all_internal: true }),
    event(3, 'attempt_finished', {
      stage: 'plan',
      attempt_id: 'plan-a',
      accepted: true,
      reason: 'plan ready',
    }, 'plan', 'plan-a'),
    event(4, 'gate_opened', { gate: 'plan', stage: 'plan' }, 'plan'),
    event(5, 'gate_resolved', { action: 'approve', approved: true }, 'plan'),
    event(6, 'attempt_finished', {
      stage: 'dev',
      attempt_id: 'dev-a',
      accepted: true,
      reason: 'done',
      result_commit: 'abcdef1',
    }, 'dev', 'dev-a'),
  ];
  const model = buildRunGraph(events, summary({ status: 'in_progress', stage: 'dev' }));

  const planGate = model.nodes.find(
    (node) => node.kind === 'gate' && node.label.includes('gate_plan'),
  );
  expect(planGate?.inferred).toBe(false);
  expect(planGate?.action?.kind).toBe('navigate');
  expect(model.source).not.toContain('approve (inferred)');
});

test('renders an inferred pending plan gate without a dev stage', () => {
  const events = [
    event(1, 'project_resolved', { summary: 'planning ticket' }),
    event(2, 'routing_resolved', { template: 'standard' }),
    event(3, 'attempt_finished', {
      stage: 'plan',
      attempt_id: 'plan-a',
      accepted: true,
      reason: 'plan ready',
    }, 'plan', 'plan-a'),
  ];
  const model = buildRunGraph(events, summary({ status: 'planned', stage: 'plan' }));

  expect(model.source).toContain('pending (inferred)');
  expect(ids(model)).not.toContain('N_DEV');
});

test('renders a pending retry gate when the plan failed', () => {
  const events = [
    event(1, 'project_resolved', { summary: 'planning ticket' }),
    event(2, 'routing_resolved', { template: 'standard' }),
    event(
      3,
      'attempt_finished',
      {
        stage: 'plan',
        attempt_id: 'plan-a',
        accepted: false,
        reason: 'plan artifact missing',
      },
      'plan',
    ),
  ];
  const model = buildRunGraph(
    events,
    summary({ status: 'waiting_retry', stage: 'plan' }),
  );

  expect(model.source).toContain('gate_retry');
  expect(model.source).toContain('pending (inferred)');
  expect(ids(model)).not.toContain('N_DEV');
});

test('renders dev fail then retry pass', () => {
  const events = [
    event(1, 'project_resolved', { summary: 'dev ticket' }),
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
    event(
      4,
      'attempt_finished',
      {
        stage: 'dev',
        attempt_id: 'dev-a',
        accepted: false,
        reason: 'dirty workspace',
      },
      'dev',
    ),
    event(
      5,
      'attempt_finished',
      {
        stage: 'dev',
        attempt_id: 'dev-b',
        accepted: true,
        reason: 'retry passed',
        result_commit: 'abcdef1',
      },
      'dev',
    ),
  ];
  const model = buildRunGraph(events, summary({ status: 'in_progress', stage: 'dev' }));

  expect(model.source).toContain('dirty workspace');
  expect(model.source).toContain('dev-b');
  expect(model.source).toContain('retry (inferred)');
});

test('renders session_failed and empty runs as degraded graphs', () => {
  const failed = buildRunGraph(
    [event(1, 'session_created', { ticket_key: 'DEMO-1' }), event(2, 'session_failed', { reason: 'jira unavailable' })],
    summary({ status: 'blocked', stage: null }),
  );
  expect(failed.known).toBe(true);
  expect(failed.source).toContain('blocked');
  expect(failed.source).toContain('jira unavailable');

  const empty = buildRunGraph([], summary({ status: 'unknown', stage: null }));
  expect(empty.known).toBe(false);
  expect(empty.source).toContain('waiting for run events');
});

test('escapes dynamic labels and keeps the signature stable', () => {
  const dangerous = [
    event(1, 'project_resolved', {
      summary: '"><script>alert(1)</script>',
    }),
    event(2, 'routing_resolved', { template: 'standard' }),
  ];
  const model = buildRunGraph(dangerous, summary({ status: 'in_progress' }));

  expect(model.source).not.toContain('<script>');
  expect(model.source).toContain('&lt;script&gt;');
  expect(model.source).toContain('&quot;&gt;');
  expect(buildRunGraph(dangerous, summary({ status: 'in_progress' })).signature).toBe(
    model.signature,
  );
  expect(
    buildRunGraph(
      [...dangerous, event(3, 'attempt_started', { stage: 'plan', attempt_id: 'plan-a' }, 'plan', 'plan-a')],
      summary({ status: 'in_progress' }),
    ).signature,
  ).not.toBe(model.signature);
});

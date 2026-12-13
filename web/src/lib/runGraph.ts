import type { RunEvent, RunSummary } from './api';
import { stageLabel } from './labels';

export type GraphAction =
  | { kind: 'scroll'; target: string }
  | { kind: 'navigate'; to: string };

export type GraphNode = {
  id: string;
  label: string;
  kind: 'stage' | 'attempt' | 'gate' | 'terminal';
  status: 'ok' | 'fail' | 'active' | 'pending' | 'inferred';
  action?: GraphAction;
  inferred?: boolean;
};

export type GraphEdge = {
  from: string;
  to: string;
  label?: string;
  dashed?: boolean;
};

export type RunGraphModel = {
  nodes: GraphNode[];
  edges: GraphEdge[];
  source: string;
  signature: string;
  actions: Record<string, GraphAction>;
  known: boolean;
};

type AttemptRecord = {
  id: string;
  stage: 'plan' | 'dev' | 'test';
  seq: number;
  accepted: boolean | null;
  reason: string;
  commit: string | null;
  planChars: number | null;
};

type GateRecord = {
  id: string;
  gate: string;
  stage: string | null;
  reason: string;
  attemptId: string | null;
  seq: number;
  action: string | null;
  inferred: boolean;
};

function text(value: unknown): string {
  return typeof value === 'string' ? value : '';
}

function bool(value: unknown): boolean | null {
  return typeof value === 'boolean' ? value : null;
}

function short(value: string, max: number): string {
  const clean = value.replace(/\s+/g, ' ').trim();
  return clean.length > max ? `${clean.slice(0, max - 1)}…` : clean;
}

function escapeText(value: string): string {
  return value
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function escapeLabel(value: string): string {
  return value.split('<br/>').map(escapeText).join('<br/>');
}

const ACTION_LABELS: Record<string, string> = {
  approve: '批准',
  reject: '拒绝',
  retry: '重试',
  abort: '终止',
  pending: '待处理',
  blocked: '阻塞',
};

const GATE_LABELS: Record<string, string> = {
  plan: '计划闸门',
  limit: '限额闸门',
  retry: '重试闸门',
};

const EDGE_LABELS: Record<string, string> = {
  approve: '批准',
  reject: '拒绝',
  retry: '重试',
  abort: '终止',
};

function actionLabel(value: string): string {
  return ACTION_LABELS[value] ?? value;
}

function gateLabel(value: string): string {
  return GATE_LABELS[value] ?? value;
}

function edgeDisplayLabel(value: string): string {
  return EDGE_LABELS[value] ?? value;
}

function latest(
  events: RunEvent[],
  type: string,
): RunEvent | undefined {
  return [...events].reverse().find((event) => event.type === type);
}

function collectAttempts(events: RunEvent[]): AttemptRecord[] {
  const records = new Map<string, AttemptRecord>();
  for (const event of events) {
    if (event.type === 'attempt_started') {
      const id = text(event.payload.attempt_id) || event.attempt_id;
      const stage = text(event.payload.stage) || event.stage;
      if (!id || !stage || !['plan', 'dev'].includes(stage)) continue;
      records.set(id, {
        id,
        stage: stage as 'plan' | 'dev',
        seq: event.seq,
        accepted: null,
        reason: '',
        commit: null,
        planChars: null,
      });
    }
    if (event.type === 'attempt_finished') {
      const id = text(event.payload.attempt_id) || event.attempt_id;
      const stage = text(event.payload.stage) || event.stage;
      if (!id || !stage || !['plan', 'dev', 'test'].includes(stage)) continue;
      const existing = records.get(id);
      const plan = typeof event.payload.plan_content === 'string'
        ? event.payload.plan_content.length
        : existing?.planChars ?? null;
      records.set(id, {
        id,
        stage: stage as AttemptRecord['stage'],
        seq: existing?.seq ?? event.seq,
        accepted: bool(event.payload.accepted),
        reason: text(event.payload.reason),
        commit: text(event.payload.result_commit) || null,
        planChars: plan,
      });
    }
    if (event.type === 'test_finished') {
      const id = text(event.payload.attempt_id) || event.attempt_id;
      if (!id) continue;
      records.set(id, {
        id,
        stage: 'test',
        seq: event.seq,
        accepted: bool(event.payload.accepted),
        reason: text(event.payload.reason),
        commit: null,
        planChars: null,
      });
    }
  }
  return [...records.values()].sort((a, b) => a.seq - b.seq);
}

function collectGates(events: RunEvent[]): GateRecord[] {
  const opened = events.filter((event) => event.type === 'gate_opened');
  const resolved = events.filter((event) => event.type === 'gate_resolved');
  const used = new Set<number>();
  return opened.map((event) => {
    const resolution = resolved.find(
      (candidate) =>
        candidate.seq > event.seq &&
        !used.has(candidate.seq) &&
        (!candidate.stage ||
          !event.stage ||
          candidate.stage === event.stage),
    );
    if (resolution) used.add(resolution.seq);
    return {
      id: `GATE_${event.seq}`,
      gate: text(event.payload.gate) || 'gate',
      stage: text(event.payload.stage) || event.stage || null,
      reason: text(event.payload.reason),
      attemptId: text(event.payload.attempt_id) || null,
      seq: event.seq,
      action: resolution ? text(resolution.payload.action) || null : null,
      inferred: false,
    };
  });
}

function attemptLabel(attempt: AttemptRecord): string {
  const lines = [attempt.id];
  if (attempt.accepted === null) {
    lines.push('执行中');
  } else if (attempt.accepted) {
    lines.push('已接受');
  } else {
    lines.push('失败');
  }
  if (attempt.stage === 'dev' && attempt.commit) {
    lines.push(attempt.commit.slice(0, 7));
  }
  if (attempt.reason) {
    lines.push(short(attempt.reason, 52));
  } else if (attempt.planChars) {
    lines.push(`${attempt.planChars} 字符`);
  }
  return lines.join('<br/>');
}

function attemptId(stage: string, index: number): string {
  return `N_${stage.toUpperCase()}_A${index + 1}`;
}

export function buildRunGraph(
  eventsInput: RunEvent[],
  summary: RunSummary,
): RunGraphModel {
  const events = [...eventsInput].sort((a, b) => a.seq - b.seq);
  const nodes: GraphNode[] = [];
  const edges: GraphEdge[] = [];
  const actions: Record<string, GraphAction> = {};
  const addNode = (
    id: string,
    label: string,
    kind: GraphNode['kind'],
    status: GraphNode['status'],
    action?: GraphAction,
    inferred = false,
  ): GraphNode => {
    const node = { id, label, kind, status, action, inferred };
    nodes.push(node);
    if (action) actions[id] = action;
    return node;
  };
  const addEdge = (
    from: string,
    to: string,
    label?: string,
    dashed = false,
  ) => {
    edges.push({ from, to, label, dashed });
  };
  const runId = summary.run_id;
  const gateAction: GraphAction = {
    kind: 'navigate',
    to: `/sessions?run=${encodeURIComponent(runId)}`,
  };
  const scroll = (target: string): GraphAction => ({ kind: 'scroll', target });

  addNode('N_START', '开始', 'terminal', 'ok', scroll('#run-top'));
  const projectEvent = latest(events, 'project_resolved');
  const routeEvent = latest(events, 'routing_resolved');
  const failureEvent =
    latest(events, 'session_failed') ?? latest(events, 'action_failed');
  if (!projectEvent && !events.some((event) => event.type === 'attempt_finished')) {
    if (failureEvent) {
      const reason = text(failureEvent.payload.reason) || '阻塞';
      addNode(
        'N_BLOCKED',
        `阻塞<br/>${short(reason, 56)}`,
        'terminal',
        'fail',
        scroll('#run-top'),
      );
      addEdge('N_START', 'N_BLOCKED');
      return {
        nodes,
        edges,
        source: renderSource(nodes, edges),
        signature: signatureOf(nodes, edges),
        actions,
        known: true,
      };
    }
    addNode(
      'N_WAITING',
      '等待运行事件',
      'stage',
      'pending',
    );
    addEdge('N_START', 'N_WAITING', undefined, true);
    return {
      nodes,
      edges,
      source: renderSource(nodes, edges),
      signature: signatureOf(nodes, edges),
      actions,
      known: false,
    };
  }

  let previous = 'N_START';
  if (projectEvent) {
    const ticket = text(projectEvent.payload.summary) || runId;
    addNode(
      'N_INGEST',
      `读取工单<br/>${short(ticket, 48)}`,
      'stage',
      'ok',
      scroll('#run-top'),
    );
    addEdge(previous, 'N_INGEST');
    previous = 'N_INGEST';
  }
  if (routeEvent) {
    const template = text(routeEvent.payload.template) || summary.template || '—';
    const internal = routeEvent.payload.all_internal === true;
    addNode(
      'N_ROUTE',
      `路由<br/>${template}${internal ? ' · 仅内部' : ''}`,
      'stage',
      'ok',
      scroll('#run-top'),
    );
    addEdge(previous, 'N_ROUTE');
    previous = 'N_ROUTE';
  }

  const attempts = collectAttempts(events);
  const gates = collectGates(events);
  const usedGates = new Set<string>();
  const planAttempts = attempts.filter((attempt) => attempt.stage === 'plan');
  const devAttempts = attempts.filter((attempt) => attempt.stage === 'dev');
  const testAttempts = attempts.filter((attempt) => attempt.stage === 'test');
  const jiraEvent = latest(events, 'jira_sync');
  const retroEvent = latest(events, 'retrospect');
  const sessionFailed = latest(events, 'session_failed');
  const actionFailed = latest(events, 'action_failed');
  const known = Boolean(
    projectEvent || routeEvent || attempts.length || jiraEvent || sessionFailed,
  );

  const addStage = (
    id: string,
    label: string,
    status: GraphNode['status'],
    target: string,
  ) => addNode(id, label, 'stage', status, scroll(target));

  const retryGate = (
    stage: string,
    attempt: AttemptRecord,
    hasLaterAttempt: boolean,
  ): GateRecord => {
    const explicit = gates.find(
      (gate) =>
        gate.gate === 'retry' &&
        gate.stage === stage &&
        !usedGates.has(gate.id),
    );
    if (explicit) {
      usedGates.add(explicit.id);
      return {
        ...explicit,
        action:
          explicit.action ??
          (hasLaterAttempt
            ? 'retry'
            : summary.status === 'waiting_retry'
              ? 'pending'
              : 'blocked'),
      };
    }
    const action = hasLaterAttempt
      ? 'retry'
      : summary.status === 'waiting_retry'
        ? 'pending'
        : 'blocked';
    return {
      id: `GATE_RETRY_${stage.toUpperCase()}_${attempt.seq}`,
      gate: 'retry',
      stage,
      reason: attempt.reason,
      attemptId: attempt.id,
      seq: attempt.seq,
      action,
      inferred: true,
    };
  };

  const addGateNode = (gate: GateRecord): string => {
    const action = gate.action ?? 'pending';
    const gateTitle = gateLabel(gate.gate);
    const actionText = `${actionLabel(action)}${gate.inferred ? '（推断）' : ''}`;
    const status: GraphNode['status'] =
      action === 'reject' || action === 'abort' || action === 'blocked'
        ? 'fail'
        : action === 'pending'
          ? 'pending'
          : gate.inferred
            ? 'inferred'
            : 'ok';
    const label = `${gateTitle}<br/>${
      gate.stage ? stageLabel(gate.stage) : ''
    } · ${actionText}`;
    addNode(
      `N_${gate.id}`,
      label,
      'gate',
      status,
      gateAction,
      gate.inferred,
    );
    return `N_${gate.id}`;
  };

  // Plan
  addStage('N_PLAN', '计划', 'ok', '#plan');
  if (previous !== 'N_PLAN') addEdge(previous, 'N_PLAN');
  let planLast: string | null = null;
  planAttempts.forEach((attempt, index) => {
    const id = attemptId('plan', index);
    addNode(
      id,
      attemptLabel(attempt),
      'attempt',
      attempt.accepted === false ? 'fail' : attempt.accepted === null ? 'active' : 'ok',
      scroll('#plan'),
    );
    addEdge(index === 0 ? 'N_PLAN' : 'N_PLAN', id);
    planLast = id;
  });
  if (
    !planLast &&
    (summary.stage === 'plan' || planAttempts.length === 0) &&
    summary.status === 'starting'
  ) {
    nodes.find((node) => node.id === 'N_PLAN')!.status = 'active';
  }

  let planGate: GateRecord | null =
    gates.find((gate) => gate.gate === 'plan') ?? null;
  if (planGate) usedGates.add(planGate.id);
  const planAccepted = planAttempts.some((attempt) => attempt.accepted === true);
  const laterStageExists = devAttempts.length > 0 || testAttempts.length > 0 || Boolean(jiraEvent);
  if (!planGate && planAccepted) {
    if (laterStageExists) {
      planGate = {
        id: 'GATE_PLAN_INFERRED',
        gate: 'plan',
        stage: 'plan',
        reason: '',
        attemptId: planLast,
        seq: planAttempts[0]?.seq ?? 0,
        action: 'approve',
        inferred: true,
      };
    } else if (summary.status === 'planned') {
      planGate = {
        id: 'GATE_PLAN_INFERRED',
        gate: 'plan',
        stage: 'plan',
        reason: '',
        attemptId: planLast,
        seq: planAttempts[0]?.seq ?? 0,
        action: 'pending',
        inferred: true,
      };
    } else if (summary.status === 'blocked') {
      planGate = {
        id: 'GATE_PLAN_INFERRED',
        gate: 'plan',
        stage: 'plan',
        reason: '',
        attemptId: planLast,
        seq: planAttempts[0]?.seq ?? 0,
        action: 'reject',
        inferred: true,
      };
    }
  }
  if (planGate && !planGate.action) {
    planGate.action = laterStageExists ? 'approve' : 'pending';
  }

  let blocked = false;
  if (!planGate && planAttempts.length > 0) {
    const lastPlan = planAttempts[planAttempts.length - 1];
    if (lastPlan.accepted === false) {
      const gate = retryGate('plan', lastPlan, false);
      const retryNode = addGateNode(gate);
      addEdge(planLast ?? 'N_PLAN', retryNode);
      if (gate.action === 'blocked') {
        addNode('N_BLOCKED', '阻塞', 'terminal', 'fail', scroll('#run-top'));
        addEdge(retryNode, 'N_BLOCKED');
        blocked = true;
      }
    }
  }
  if (planGate) {
    const gateNode = addGateNode(planGate);
    addEdge(planLast ?? 'N_PLAN', gateNode);
    const action = planGate.action ?? 'pending';
    if (action === 'approve' || action === 'retry') {
      // continue to dev below
    } else if (action === 'reject' || action === 'abort') {
      addNode('N_BLOCKED', '阻塞', 'terminal', 'fail', scroll('#run-top'));
      addEdge(gateNode, 'N_BLOCKED');
      blocked = true;
    }
  }

  const planApproved =
    !blocked &&
    ((planGate !== null &&
      (planGate.action === 'approve' || planGate.action === 'retry')) ||
      (!planGate && planAccepted));

  let testLast: string | null = null;
  let devLast: string | null = null;

  if (!blocked && (planApproved || devAttempts.length > 0 || summary.stage === 'dev')) {
    addStage(
      'N_DEV',
      '开发',
      summary.stage === 'dev' && summary.status !== 'done' ? 'active' : 'ok',
      '#dev-diff',
    );
    const gateNode = planGate ? `N_${planGate.id}` : planLast;
    if (gateNode) addEdge(gateNode, 'N_DEV', planGate?.inferred ? 'approve' : undefined);
    let entry = 'N_DEV';
    for (let index = 0; index < devAttempts.length; index += 1) {
      const attempt = devAttempts[index];
      const id = attemptId('dev', index);
      addNode(
        id,
        attemptLabel(attempt),
        'attempt',
        attempt.accepted === false ? 'fail' : attempt.accepted === null ? 'active' : 'ok',
        scroll('#dev-diff'),
      );
      addEdge(entry, id);
      if (attempt.accepted === null) {
        entry = id;
        break;
      }
      if (attempt.accepted) {
        devLast = id;
        entry = id;
        break;
      }
      const hasLater = index < devAttempts.length - 1;
      const gate = retryGate('dev', attempt, hasLater);
      const retryNode = addGateNode(gate);
      addEdge(id, retryNode);
      const action = gate.action ?? (hasLater ? 'retry' : 'pending');
      if (action === 'retry' && hasLater) {
        addEdge(retryNode, 'N_DEV', 'retry');
        entry = 'N_DEV';
        continue;
      }
      if (action === 'retry') {
        entry = retryNode;
        break;
      }
      addNode('N_BLOCKED', '阻塞', 'terminal', 'fail', scroll('#run-top'));
      addEdge(retryNode, 'N_BLOCKED');
      blocked = true;
      break;
    }
  }

  if (!blocked && (devLast || testAttempts.length > 0 || summary.stage === 'test')) {
    addStage(
      'N_TEST',
      '测试',
      summary.stage === 'test' && summary.status !== 'done' ? 'active' : 'ok',
      '#test-report',
    );
    if (devLast) addEdge(devLast, 'N_TEST');
    let entry = 'N_TEST';
    for (let index = 0; index < testAttempts.length; index += 1) {
      const attempt = testAttempts[index];
      const id = attemptId('test', index);
      addNode(
        id,
        attemptLabel(attempt),
        'attempt',
        attempt.accepted === false ? 'fail' : attempt.accepted === null ? 'active' : 'ok',
        scroll('#test-report'),
      );
      addEdge(entry, id);
      if (attempt.accepted === null) {
        entry = id;
        break;
      }
      if (attempt.accepted) {
        testLast = id;
        entry = id;
        break;
      }
      const hasLater = index < testAttempts.length - 1;
      const gate = retryGate('test', attempt, hasLater);
      const retryNode = addGateNode(gate);
      addEdge(id, retryNode);
      const action = gate.action ?? (hasLater ? 'retry' : 'pending');
      if (action === 'retry' && hasLater) {
        addEdge(retryNode, 'N_TEST', 'retry');
        entry = 'N_TEST';
        continue;
      }
      if (action === 'retry') {
        entry = retryNode;
        break;
      }
      addNode('N_BLOCKED', '阻塞', 'terminal', 'fail', scroll('#run-top'));
      addEdge(retryNode, 'N_BLOCKED');
      blocked = true;
      break;
    }
  }

  let finalNode: string | null = testLast;
  if (!blocked && jiraEvent) {
    const result = jiraEvent.payload;
    const transition = result.transition as Record<string, unknown> | undefined;
    const transitionObject = transition?.transition as Record<string, unknown> | undefined;
    const transitionName =
      text(transitionObject?.name) || text(result.status) || 'Jira 回写';
    addNode(
      'N_JIRA',
      `Jira 回写<br/>评论 ${text(result.comment_id) || '—'}<br/>${transitionName}`,
      'stage',
      'ok',
      scroll('#jira-sync'),
    );
    if (finalNode) addEdge(finalNode, 'N_JIRA');
    else if (testAttempts.length > 0) addEdge('N_TEST', 'N_JIRA');
    finalNode = 'N_JIRA';
  }
  if (!blocked && retroEvent) {
    addNode(
      'N_RETRO',
      `复盘<br/>知识 ${String(retroEvent.payload.knowledge_count ?? 0)}`,
      'stage',
      'ok',
      scroll('#evaluation'),
    );
    if (finalNode) addEdge(finalNode, 'N_RETRO');
    finalNode = 'N_RETRO';
  }

  if (sessionFailed || actionFailed || summary.status === 'blocked') {
    if (!nodes.some((node) => node.id === 'N_BLOCKED')) {
      const reason =
        text(sessionFailed?.payload.reason) ||
        text(actionFailed?.payload.reason) ||
        '阻塞';
      addNode(
        'N_BLOCKED',
        `阻塞<br/>${short(reason, 56)}`,
        'terminal',
        'fail',
        scroll('#run-top'),
      );
      if (finalNode) addEdge(finalNode, 'N_BLOCKED');
    }
  } else if (summary.status === 'done') {
    addNode('N_DONE', '完成', 'terminal', 'ok', scroll('#run-top'));
    if (finalNode) addEdge(finalNode, 'N_DONE');
    else addEdge('N_START', 'N_DONE');
  }

  return {
    nodes,
    edges,
    source: renderSource(nodes, edges),
    signature: signatureOf(nodes, edges),
    actions,
    known,
  };
}

function renderSource(nodes: GraphNode[], edges: GraphEdge[]): string {
  const lines = ['flowchart TB'];
  for (const node of nodes) {
    const label = escapeLabel(node.label);
    const shape =
      node.kind === 'terminal'
        ? `(["${label}"])`
        : node.kind === 'gate'
          ? `{"${label}"}`
          : `["${label}"]`;
    lines.push(`  ${node.id}${shape}`);
  }
  for (const edge of edges) {
    const arrow = edge.dashed ? '-.->' : '-->';
    const label = edge.label
      ? `|${escapeText(edgeDisplayLabel(edge.label))}|`
      : '';
    lines.push(`  ${edge.from} ${arrow}${label} ${edge.to}`);
  }
  lines.push(
    '  classDef stage fill:#eef6ff,stroke:#1f6feb,color:#0b1f33;',
    '  classDef attempt fill:#f8fafc,stroke:#64748b,color:#0f172a;',
    '  classDef gate fill:#fff4e5,stroke:#d97706,color:#5a3a00;',
    '  classDef ok fill:#e8f7ef,stroke:#15803d,color:#0b3d20;',
    '  classDef fail fill:#fdecec,stroke:#dc2626,color:#5a1010;',
    '  classDef active fill:#e0f2fe,stroke:#0284c7,color:#082f49;',
    '  classDef pending fill:#f1f1ee,stroke:#666,color:#222;',
    '  classDef inferred stroke-dasharray:5 3;',
    '  classDef terminal fill:#f1f1ee,stroke:#666,color:#222;',
  );
  for (const node of nodes) {
    if (node.inferred) lines.push(`  class ${node.id} inferred;`);
    if (node.kind === 'gate') lines.push(`  class ${node.id} gate;`);
    if (node.kind === 'terminal') lines.push(`  class ${node.id} terminal;`);
    if (node.kind === 'stage') lines.push(`  class ${node.id} stage;`);
    if (node.kind === 'attempt') lines.push(`  class ${node.id} attempt;`);
    if (!(node.inferred && node.status === 'inferred')) {
      lines.push(`  class ${node.id} ${node.status};`);
    }
  }
  return lines.join('\n');
}

function signatureOf(nodes: GraphNode[], edges: GraphEdge[]): string {
  return JSON.stringify({
    nodes: nodes.map((node) => [
      node.id,
      node.label,
      node.kind,
      node.status,
      node.inferred ?? false,
    ]),
    edges: edges.map((edge) => [edge.from, edge.to, edge.label ?? '', edge.dashed ?? false]),
  });
}

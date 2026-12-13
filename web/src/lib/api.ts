const API_BASE = import.meta.env.VITE_API_BASE_URL ?? '/api';

export type RunEvent = {
  id: number;
  run_id: string;
  seq: number;
  type: string;
  stage: string | null;
  attempt_id: string | null;
  payload: Record<string, unknown>;
  created_at: string;
};

export type RunSummary = {
  run_id: string;
  status: string;
  stage: string | null;
  template: string | null;
  sensitive: boolean;
  updated_at: string;
  attempts: number;
  last_event_type: string;
  project_id?: string | null;
};

export type RunAction =
  | 'approve'
  | 'reject'
  | 'retry'
  | 'abort'
  | 'stop'
  | 'limit-continue'
  | 'limit-restart';

export type RoutingStage = {
  agent: string | null;
  provider: string | null;
  model: string | null;
  internal: boolean | null;
  profile: string | null;
  base_url_env: string | null;
  auth_token_env: string | null;
};

export type RoutingTemplate = {
  name: string;
  sensitivity: string | null;
  internal_only: boolean;
  orchestrator: RoutingStage;
  stages: Record<'plan' | 'dev' | 'test', RoutingStage>;
};

export type RoutingOptions = {
  agents: string[];
  templates: RoutingTemplate[];
};

export type StageOverride = {
  agent?: 'claude-code' | 'dsh';
  model?: string;
};

export type Scorecard = {
  available: boolean;
  run_id: string | null;
  template: string | null;
  attempts: number;
  accepted: number;
  rejected: number;
  rework: number;
  retries: number;
  human_gate_resolutions: number;
  plan_first_pass: boolean;
  test_pass: boolean;
  cost_usd: number;
  input_tokens: number;
  cache_read_input_tokens: number;
  output_tokens: number;
  turns: number;
  duration_ms: number;
  knowledge_refs: number;
  zero_external_calls: boolean;
  external_scopes: string[];
  by_stage: Record<
    string,
    {
      attempts: number;
      accepted: number;
      rejected: number;
      cost_usd: number;
      input_tokens: number;
      cache_read_input_tokens: number;
      output_tokens: number;
      turns: number;
      duration_ms: number;
      template: string | null;
      model: string | null;
    }
  >;
};

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, {
    headers: { 'Content-Type': 'application/json', ...(init?.headers ?? {}) },
    ...init,
  });
  if (!response.ok) {
    const detail = await response.text();
    throw new Error(detail || `Request failed: ${response.status}`);
  }
  return (await response.json()) as T;
}

export function fetchRuns(): Promise<RunSummary[]> {
  return request<RunSummary[]>('/runs');
}

export function startRun(
  ticketKey: string,
  options?: {
    template?: string;
    stage_overrides?: Record<string, StageOverride>;
  },
): Promise<{ run_id: string; status: string; interrupt: unknown[] }> {
  return request('/runs', {
    method: 'POST',
    body: JSON.stringify({
      ticket_key: ticketKey,
      ...(options?.template ? { template: options.template } : {}),
      ...(options?.stage_overrides
        ? { stage_overrides: options.stage_overrides }
        : {}),
    }),
  });
}

export function fetchRoutingOptions(): Promise<RoutingOptions> {
  return request<RoutingOptions>('/routing/options');
}

export function fetchRun(runId: string): Promise<RunSummary> {
  return request<RunSummary>(`/runs/${encodeURIComponent(runId)}`);
}

export function fetchScorecard(runId: string): Promise<Scorecard> {
  return request<Scorecard>(`/runs/${encodeURIComponent(runId)}/scorecard`);
}

export function postRunAction(
  runId: string,
  action: RunAction,
  decision?: Record<string, unknown>,
): Promise<{ run_id: string; action: RunAction; accepted: boolean }> {
  return request(`/runs/${encodeURIComponent(runId)}/actions`, {
    method: 'POST',
    body: JSON.stringify({ action, decision }),
  });
}

export type KnowledgeEntry = {
  id: number;
  project_id: string;
  run_id: string | null;
  ticket_key: string | null;
  type: string;
  content: string;
  status: 'proposed' | 'accepted' | 'rejected';
  confidence: number;
  provenance: Record<string, unknown>;
  created_at: string;
  updated_at: string;
};

export function fetchKnowledge(
  status?: string,
): Promise<KnowledgeEntry[]> {
  const query = status ? `?status=${encodeURIComponent(status)}` : '';
  return request<KnowledgeEntry[]>(`/knowledge${query}`);
}

export function decideKnowledge(
  entryId: number,
  decision: 'accept' | 'reject',
): Promise<KnowledgeEntry> {
  return request<KnowledgeEntry>(`/knowledge/${entryId}/${decision}`, {
    method: 'POST',
  });
}

export type PromptSnapshot = {
  attempt_id: string;
  stage: string;
  prompt_ref: string;
  prompt_sha256: string | null;
  prompt_chars: number | null;
  prompt_version: string | null;
  template: string | null;
  model: string | null;
  knowledge_refs: number | null;
  seq: number;
};

export type PromptDetail = PromptSnapshot & {
  content: string;
  previous_attempt_id: string | null;
  diff: string | null;
};

export function fetchPrompts(runId: string): Promise<PromptSnapshot[]> {
  return request<PromptSnapshot[]>(
    `/runs/${encodeURIComponent(runId)}/prompts`,
  );
}

export function fetchPrompt(
  runId: string,
  attemptId: string,
): Promise<PromptDetail> {
  return request<PromptDetail>(
    `/runs/${encodeURIComponent(runId)}/prompts/${encodeURIComponent(attemptId)}`,
  );
}

export function sendMessage(
  runId: string,
  message: string,
): Promise<{ run_id: string; reply: string; status: string; error: string | null }> {
  return request(`/runs/${encodeURIComponent(runId)}/messages`, {
    method: 'POST',
    body: JSON.stringify({ message }),
  });
}

export function runEventsUrl(runId: string, afterSeq = 0): string {
  return `${API_BASE}/runs/${encodeURIComponent(runId)}/events?after_seq=${afterSeq}`;
}

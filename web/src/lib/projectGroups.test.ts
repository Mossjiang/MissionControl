import type { RunSummary } from './api';
import {
  UNASSIGNED_PROJECT_LABEL,
  groupRunsByProject,
} from './projectGroups';

function run(runId: string, projectId?: string | null): RunSummary {
  return {
    run_id: runId,
    status: 'in_progress',
    stage: 'dev',
    template: 'standard',
    sensitive: false,
    updated_at: '2026-12-07T00:00:00Z',
    attempts: 1,
    last_event_type: 'attempt_started',
    project_id: projectId,
  };
}

test('sorts named groups and puts unassigned runs last', () => {
  const groups = groupRunsByProject([
    run('DEMO-1', 'ZETA'),
    run('DEMO-2'),
    run('DEMO-3', 'ALPHA'),
    run('DEMO-4', 'ZETA'),
  ]);

  expect(groups.map((group) => group.projectId)).toEqual([
    'ALPHA',
    'ZETA',
    null,
  ]);
  expect(groups.map((group) => group.label)).toEqual([
    'ALPHA',
    'ZETA',
    UNASSIGNED_PROJECT_LABEL,
  ]);
  expect(groups[1].runs.map((item) => item.run_id)).toEqual([
    'DEMO-1',
    'DEMO-4',
  ]);
  expect(groups[2].runs.map((item) => item.run_id)).toEqual(['DEMO-2']);
});

test('treats blank project ids as unassigned', () => {
  const groups = groupRunsByProject([
    run('DEMO-1', '  '),
    run('DEMO-2', 'DEMO'),
  ]);

  expect(groups.map((group) => [group.projectId, group.label])).toEqual([
    ['DEMO', 'DEMO'],
    [null, UNASSIGNED_PROJECT_LABEL],
  ]);
});

test('returns no groups for no runs', () => {
  expect(groupRunsByProject([])).toEqual([]);
});

import type { RunSummary } from './api';

export const UNASSIGNED_PROJECT_LABEL = '未定位项目';

export type ProjectRunGroup = {
  projectId: string | null;
  label: string;
  runs: RunSummary[];
};

export function groupRunsByProject(runs: RunSummary[]): ProjectRunGroup[] {
  const buckets = new Map<string | null, RunSummary[]>();
  for (const run of runs) {
    const projectId = (run.project_id ?? '').trim() || null;
    const bucket = buckets.get(projectId);
    if (bucket) {
      bucket.push(run);
    } else {
      buckets.set(projectId, [run]);
    }
  }

  const named: ProjectRunGroup[] = [];
  let unassigned: ProjectRunGroup | null = null;
  for (const [projectId, groupRuns] of buckets) {
    const group: ProjectRunGroup = {
      projectId,
      label: projectId ?? UNASSIGNED_PROJECT_LABEL,
      runs: groupRuns,
    };
    if (projectId === null) {
      unassigned = group;
    } else {
      named.push(group);
    }
  }

  named.sort((left, right) => left.label.localeCompare(right.label, 'zh-CN'));
  return unassigned ? [...named, unassigned] : named;
}

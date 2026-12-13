import { UNASSIGNED_PROJECT_LABEL } from './projectGroups';

export const STATUS_LABELS: Record<string, string> = {
  unknown: '未知',
  starting: '启动中',
  ingested: '已读取',
  routed: '已路由',
  planned: '待审批',
  approved: '已批准',
  rejected: '已拒绝',
  in_progress: '进行中',
  testing: '测试中',
  done: '已完成',
  blocked: '已阻塞',
  waiting_retry: '等待重试',
  waiting_limit: '等待限额',
  stopping: '正在停止',
  jira_failed: 'Jira 回写失败',
};

export const STAGE_LABELS: Record<string, string> = {
  plan: '计划',
  dev: '开发',
  test: '测试',
};

export function statusLabel(value?: string | null): string {
  if (!value) return STATUS_LABELS.unknown;
  return STATUS_LABELS[value] ?? value;
}

export function stageLabel(value?: string | null): string {
  if (!value) return '—';
  return STAGE_LABELS[value] ?? value;
}

export function projectLabel(value?: string | null): string {
  const trimmed = (value ?? '').trim();
  return trimmed || UNASSIGNED_PROJECT_LABEL;
}

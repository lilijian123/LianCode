export const statusLabels = {ok: '正常', warning: '注意', error: '异常', skipped: '未配置', disabled: '已停用'};

export type DoctorCheck = {id: string; label: string; status: keyof typeof statusLabels; detail: string;
  elapsed_ms: number; suggestion?: string};
export type DoctorReport = {id: string; after_message_id: number; checks: DoctorCheck[]};

export function doctorGroups(checks: DoctorCheck[]) {
  const healthy: DoctorCheck[] = [], issues: DoctorCheck[] = [], optional: DoctorCheck[] = [];
  for (const check of checks) {
    if (check.status === 'ok') healthy.push(check);
    else if (check.status === 'skipped' || check.status === 'disabled') optional.push(check);
    else issues.push(check);
  }
  return {healthy, issues, optional};
}

export function doctorAction(check: DoctorCheck) {
  if (check.id !== 'search' || check.status === 'ok') return null;
  return check.status === 'disabled' ? 'catalog' : 'search';
}

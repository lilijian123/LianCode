export type ScheduleTiming = {
  status: string;
  one_shot: boolean;
  next_run?: string | null;
  last_status?: string | null;
};

export function localScheduleTime(value?: string | null) {
  if (!value) return '';
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return '';
  const two = (n: number) => String(n).padStart(2, '0');
  const day = [date.getFullYear(), two(date.getMonth() + 1), two(date.getDate())].join('-');
  return day + ' 周' + '日一二三四五六'[date.getDay()] + ' ' + two(date.getHours()) + ':' + two(date.getMinutes());
}

const results: Record<string, string> = {completed: '已完成', failed: '执行失败', cancelled: '已取消'};

export function scheduleSummary(row: ScheduleTiming, enabled = true) {
  const finished = results[row.status];
  const result = finished || results[row.last_status ?? ''] || (row.status === 'expired' ? '未执行' : '尚未执行');
  let next = localScheduleTime(row.next_run) || '暂无时间';
  if (row.status === 'invalid') next = '时间无效';
  else if (row.status === 'expired') next = '已过期';
  else if (row.one_shot && finished) next = '无后续计划';
  else if (row.status === 'running') next = '执行中';
  else if (!enabled || row.status === 'paused') next = '已暂停';
  else if (row.status === 'pending') next = '已排队';
  return {next, result};
}

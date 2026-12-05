import type {Model, SessionEvent, TaskBudget} from './session';

export function conversationModel(models: Pick<Model, 'name'>[], fallback: string | null, choice?: string, previous?: string) {
  return [choice, previous, fallback].find(name => models.some(model => model.name === name)) ?? models[0]?.name ?? '';
}

export function conversationMetrics(events: SessionEvent[], model?: Model, aliases?: Record<string, string>) {
  const start = events.findLast(event => event.kind === 'run_started' || event.kind === 'transport_submitted');
  const connection = start?.kind === 'run_started' ? (start.data as {connection?: string}).connection : undefined;
  const current = connection && (aliases?.[connection] ?? connection) === model?.name;
  const measurement = current && start ? events.findLast(event => event.seq > start.seq && event.kind === 'context_window') : undefined;
  const report = measurement?.data as {input_tokens: number; limit: number; estimated: boolean; cached_tokens?: number | null} | undefined;
  const input = report?.input_tokens ?? null;
  const limit = report?.limit ?? model?.context_tokens ?? null;
  const cached = report?.cached_tokens ?? null;
  return {
    input, limit, cached, estimated: report?.estimated ?? false,
    fill: input !== null && limit ? Math.min(input / limit * 100, 100) : null,
    cache: cached !== null && input && cached <= input ? cached / input * 100 : null,
  };
}

export function sessionSpend(events: SessionEvent[]) {
  const fees = new Map<string, number>();
  let missing = 0;
  let rounds = 0;
  for (const event of events) {
    if (event.kind === 'context_window' && (event.data as {estimated?: boolean}).estimated) rounds++;
    if (event.kind !== 'usage') continue;
    const record = event.data as {cost?: string; currency?: string};
    const cost = Number(record.cost);
    if (record.cost && record.currency && Number.isFinite(cost)) {
      fees.set(record.currency, (fees.get(record.currency) ?? 0) + cost);
    } else {
      missing++;
    }
  }
  const label = fees.size ? [...fees].map(([currency, cost]) =>
    `${cost.toLocaleString('zh-CN', {maximumFractionDigits: 8})} ${currency}`).join(' / ') +
    (missing ? '（部分）' : '') : missing ? '无法估算' : '—';
  return {fees, missing, label, rounds};
}

export function spendingAlerts(spend: ReturnType<typeof sessionSpend>, budget?: TaskBudget) {
  if (!budget) return [];
  const alerts = [];
  const tracked = spend.fees.get(budget.currency);
  if (budget.cost && tracked !== undefined && Math.round(tracked * 1e8) >= Math.round(Number(budget.cost) * 1e8)) {
    alerts.push(`累计估算费用已达到 ${budget.cost} ${budget.currency} 的提醒线`);
  }
  if (budget.rounds && spend.rounds >= budget.rounds) {
    alerts.push(`主 Agent 已达到 ${budget.rounds} 个模型请求轮次的提醒线`);
  }
  return alerts;
}

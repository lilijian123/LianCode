import type {Model, SessionEvent} from './session';

export function conversationModel(models: Model[], fallback: string | null, choice?: string, previous?: string) {
  return [choice, previous, fallback].find(name => models.some(model => model.name === name)) ?? models[0]?.name ?? '';
}

export function conversationMetrics(events: SessionEvent[], model?: Model) {
  const start = events.findLast(event => event.kind === 'run_started' || event.kind === 'transport_submitted');
  const current = start?.kind === 'run_started' && (start.data as {connection?: string}).connection === model?.name;
  const measurement = current ? events.findLast(event => event.seq > start.seq && event.kind === 'context_window') : undefined;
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

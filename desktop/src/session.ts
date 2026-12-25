import type {ToolCall} from './activity-data';

export type Task = {id: number; project: string; title: string};
export type ProjectSource = {kind: 'git' | 'local'; value: string};
export type ProjectDetails = {name: string; path: string; sources: ProjectSource[]};
export type Model = {
  name: string;
  endpoint: string;
  model: string;
  protocol?: string;
  input_price?: string;
  output_price?: string;
  currency?: string;
  units?: number;
  context_tokens?: number;
  max_rounds?: number;
  retries?: number;
  fallback?: string;
  tool_calling?: boolean | null;
  vision?: boolean | null;
  reasoning?: boolean | null;
};
export type Workspace = {
  projects: string[];
  project_details?: Record<string, ProjectDetails>;
  tasks: Task[];
  models: Model[];
  model_catalog: ProviderModelGroup[];
  current_project: string | null;
  selected_conversations: Record<string, number | null>;
  model_aliases?: Record<string, string>;
  current_model: string | null;
  has_usable_model?: boolean;
  conversation_models?: Record<string, string>;
};
type ModelPricing = Pick<Model, 'input_price' | 'output_price' | 'currency' | 'units'>;
type ProviderCatalogModel = {
  provider_id: string; provider_name: string; model_id: string; display_name: string; connection: string;
  is_default: boolean; capabilities: {tool_use: boolean | null; vision: boolean | null; reasoning: boolean | null};
  context_tokens: number; pricing: ModelPricing;
};
type ProviderModelGroup = {provider_id: string; provider_name: string; models: ProviderCatalogModel[]};
export type Approval = {approval_id: string; description: string; can_reuse?: boolean; reuse_label?: string;
  preview?: {kind: 'diff'; target: string; diff: string}
    | {kind: 'office'; target: string; content: string}
    | {kind: 'command'; target: string; command: string; risk: string; detail?: string}};
type Message = {role: string; content?: string | null; origin?: string; thinking?: {text?: string; elapsed_ms?: number}};
export type SessionInput = {id: string; kind: 'queue' | 'steer'; prompt: string};
export type TaskBudget = {cost: string; currency: string; rounds: number};
export type BackgroundWork = {id: string; kind: 'command' | 'subagent' | 'worktree'; label: string; action: string;
  started_ms: number; log: string; status: 'running' | 'stopping' | 'completed' | 'stopped' | 'failed'; truncated: boolean};
export type Snapshot = {task: Task; active: boolean; event_seq: number; messages: Message[]; message_ids?: number[]; compact_percent?: number;
  inputs?: SessionInput[]; budget?: TaskBudget; run_budget?: TaskBudget; approval: Approval | null; background_work?: BackgroundWork[]};
export type SessionEvent = {seq: number; kind: string; data: unknown; run?: number | null};
export type SessionView = {snapshot: Snapshot; events: SessionEvent[]};
export type SessionFrame = {ok: true; from_seq: number; events: SessionEvent[]} & (
  {snapshot: Snapshot; messages_after?: number} | {event_seq: number}
);

export function executionOutcome(events: SessionEvent[]): {status: string; detail?: string} {
  const start = events.findLastIndex(event => event.kind === 'transport_submitted' || event.kind === 'run_started');
  const outcome = events.findLast((event, index) => index > start &&
    (event.kind === 'transport_finished' || event.kind === 'state' || event.kind === 'sidecar_work_interrupted'));
  const state = outcome?.data as {status?: string; detail?: string} | undefined;
  const status = state?.status ?? '就绪';
  const detail = state?.detail ?? (events.findLast((event, index) => index > start && event.kind === 'state' &&
    (event.data as {status?: string})?.status === status)?.data as {detail?: string} | undefined)?.detail;
  // Older runs only recorded the round limit as a failure with this detail.
  if (status === '失败' && detail === '达到执行轮数上限，请缩小需求或调整模型配置后续聊') {
    return {status: '已暂停', detail: '已达到本次执行的轮数上限，可从当前进度继续。'};
  }
  return detail ? {status, detail} : {status};
}

export function mergeSessionFrame(previous: SessionView | null, frame: SessionFrame): SessionView {
  const cursor = previous?.snapshot.event_seq ?? 0;
  const end = 'snapshot' in frame ? frame.snapshot.event_seq : frame.event_seq;
  if (previous && end <= cursor) return previous;
  const next = frame.events.filter(event => event.seq > cursor);
  if (frame.from_seq > cursor || (next.at(-1)?.seq ?? cursor) !== end) {
    throw new Error('会话事件序列不连续');
  }
  let snapshot: Snapshot;
  if ('snapshot' in frame && frame.messages_after === undefined) {
    snapshot = frame.snapshot;
  } else {
    if (!previous || frame.from_seq !== cursor) throw new Error('缺少会话快照');
    const base = previous.snapshot;
    if ('snapshot' in frame) {
      if (frame.messages_after !== (base.message_ids?.at(-1) ?? 0)) throw new Error('会话消息序列不连续');
      snapshot = {...frame.snapshot, messages: [...base.messages, ...frame.snapshot.messages],
        message_ids: [...(base.message_ids ?? []), ...(frame.snapshot.message_ids ?? [])]};
    } else {
      snapshot = {...base, event_seq: end};
    }
  }
  return {snapshot, events: [...(previous?.events ?? []), ...next]};
}
export type CommandExtensions = Partial<Record<'skills' | 'agents', Record<string, {
  enabled?: boolean; description?: string; role?: string;
}>>>;

export function commandHints(extensions: CommandExtensions, query: string) {
  const commands = [
    {input: '/doctor', description: '检查本地服务与连接'},
    {input: '/compact', description: '压缩已保存的对话上下文'},
    {input: '/clear', description: '在当前项目开启空白对话'},
    {input: '/goal ', description: '设置本轮执行目标'},
    {input: '/goal status', description: '查看当前执行目标'},
    ...Object.entries(extensions.skills ?? {}).filter(([, item]) => item.enabled).map(([name, item]) =>
      ({input: `/skill ${name}\n`, description: item.description || '加载技能'})),
    ...Object.entries(extensions.agents ?? {}).filter(([, item]) => item.enabled).map(([name, item]) =>
      ({input: `/agent ${name}\n`, description: item.role || '委派子代理'})),
  ];
  return commands.filter(item => item.input.toLowerCase().startsWith(query.toLowerCase()));
}
type Tool = ToolCall & {id: string | number};
type Turn = {prompt: string; answer: string; tools: Tool[]; live: string; direct?: boolean; model?: string;
  checkpoint?: number; reverted?: boolean; fallback?: boolean; connection?: string; userId?: number; replyId?: number; steering?: string[];
  thinking?: string; thinkingMs?: number; thinkingLive?: boolean};
export type RollbackFile = {path: string; change: '新增' | '修改' | '删除'; conflict: boolean};

export function buildConversation(messages: Message[], events: SessionEvent[], active: boolean, messageIds: number[] = []) {
  const turns: Turn[] = [];
  const userTurns = new Map<number, number>();
  for (const [position, message] of messages.entries()) {
    if (message.role === 'user' && typeof message.content === 'string') {
      if (message.origin === 'internal') continue;
      if (message.origin === 'steer') {
        const turn = turns.at(-1);
        if (turn) (turn.steering ??= []).push(message.content);
        continue;
      }
      if (messageIds[position] !== undefined) userTurns.set(messageIds[position], turns.length);
      turns.push({prompt: message.content, answer: '', tools: [], live: '', userId: messageIds[position]});
    } else if (message.role === 'assistant' && typeof message.content === 'string') {
      const turn = turns.at(-1);
      if (turn) {
        turn.answer += message.content;
        turn.replyId = messageIds[position];
        if (message.thinking?.text) {
          turn.thinking = (turn.thinking ?? '') + message.thinking.text;
          turn.thinkingMs = (turn.thinkingMs ?? 0) + (message.thinking.elapsed_ms ?? 0);
        }
      }
    }
  }

  let index = -1;
  let pendingRun = false;
  const calls = new Map<string, Tool>();
  const runTurns = new Map<number, number>();
  const unavailableCheckpoints = new Set<number>();
  const revertedRuns = new Set<number>();
  const reasoning = new Map<Turn, {text: string; complete: number; current: number; running: boolean}>();
  for (const event of events) {
    if (event.kind === 'run_user_message') {
      const reference = event.data as {run: number; message: number};
      const turn = userTurns.get(reference.message);
      if (turn !== undefined) runTurns.set(reference.run, turn);
    }
    if (event.kind === 'rollback_applied' || event.kind === 'round_checkpoint_expired') {
      const {run} = event.data as {run: number};
      unavailableCheckpoints.add(run);
      if (event.kind === 'rollback_applied') revertedRuns.add(run);
    }
  }
  for (const {seq, kind, data, run} of events) {
    if (kind === 'transport_submitted') {
      index++;
      pendingRun = true;
    } else if (kind === 'run_started') {
      if (!pendingRun) index++;
      const started = data as {run?: number} | null;
      index = runTurns.get(started?.run ?? -1) ?? index;
      pendingRun = false;
    } else if (kind === 'transport_finished') {
      if (pendingRun) index--;
      pendingRun = false;
    }
    const owner = run == null ? index : runTurns.get(run) ?? index;
    const turn = turns[owner];
    if (!turn) continue;
    if (kind === 'run_started') {
      const started = data as {direct_tool?: string; model?: string; connection?: string} | null;
      if (started?.model) turn.model = started.model;
      if (started?.connection) turn.connection = started.connection;
      if (started?.direct_tool) {
        turn.direct = true;
        turn.answer = '';
      }
    } else if (kind === 'model_fallback') {
      const fallback = data as {model: string; connection?: string};
      turn.model = fallback.model;
      turn.connection = fallback.connection;
      turn.fallback = true;
    } else if (kind === 'round_checkpoint') {
      const run = (data as {run: number}).run;
      if (!unavailableCheckpoints.has(run)) turn.checkpoint = run;
      if (revertedRuns.has(run)) turn.reverted = true;
    } else if (kind === 'reasoning_delta' || kind === 'reasoning_end') {
      const report = data as {text?: string; elapsed_ms: number};
      const view = reasoning.get(turn) ?? {text: '', complete: 0, current: 0, running: false};
      if (kind === 'reasoning_delta') {
        view.text += report.text ?? '';
        view.current = report.elapsed_ms;
        view.running = true;
      } else {
        view.complete += report.elapsed_ms;
        view.current = 0;
        view.running = false;
      }
      reasoning.set(turn, view);
    } else if (kind === 'text' && !turn.direct) {
      turn.live += data as string;
    } else if (kind === 'tool_output') {
      const {id, text} = data as {id: string; text: string};
      const tool = calls.get(`${owner}:${id}`);
      if (tool) tool.stream = (tool.stream ?? '') + text;
    } else if (kind === 'tool_started' || kind === 'tool_finished') {
      const record = data as Partial<ToolCall> & {id?: string; call_id?: string; name: string; duration_ms?: number};
      const id = record.id ?? record.call_id ?? seq;
      const key = `${owner}:${id}`;
      const existing = calls.get(key);
      const report = {id, name: record.name, status: record.status ?? 'running', source: record.source ?? existing?.source,
        arguments: record.arguments ?? existing?.arguments, output: record.output ?? existing?.output,
        duration: record.duration_ms ?? existing?.duration};
      if (existing) {
        Object.assign(existing, report);
      } else {
        calls.set(key, report);
        turn.tools.push(report);
      }
    }
  }
  const last = turns.at(-1);
  if (active && last?.live && last.live.startsWith(last.answer)) last.answer = last.live;
  for (const [turn, view] of reasoning) {
    if (view.text.startsWith(turn.thinking ?? '')) {
      turn.thinking = view.text;
      turn.thinkingMs = Math.max(turn.thinkingMs ?? 0, view.complete + view.current);
    }
    turn.thinkingLive = turn === last && active && view.running;
  }
  return turns;
}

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
};
export type Workspace = {
  projects: string[];
  project_details?: Record<string, ProjectDetails>;
  tasks: Task[];
  models: Model[];
  current_project: string | null;
  selected_conversations: Record<string, number | null>;
  current_model: string | null;
  conversation_models?: Record<string, string>;
};
export type Approval = {approval_id: string; description: string; can_reuse?: boolean; reuse_label?: string};
type Message = {role: string; content?: string | null};
export type Snapshot = {task: Task; active: boolean; event_seq: number; messages: Message[]; message_ids?: number[]; approval: Approval | null};
export type SessionEvent = {seq: number; kind: string; data: unknown; run?: number | null};
export type SessionView = {snapshot: Snapshot; events: SessionEvent[]};
export type SessionFrame = SessionView & {ok: true; from_seq: number};

export function mergeSessionFrame(previous: SessionView | null, frame: SessionFrame): SessionView {
  const cursor = previous?.snapshot.event_seq ?? 0;
  const {snapshot} = frame;
  if (previous && snapshot.event_seq <= cursor) return previous;
  const next = frame.events.filter(event => event.seq > cursor);
  if (frame.from_seq > cursor || (next.at(-1)?.seq ?? cursor) !== snapshot.event_seq) {
    throw new Error('会话事件序列不连续');
  }
  return {snapshot, events: [...(previous?.events ?? []), ...next]};
}
export type CommandExtensions = Partial<Record<'skills' | 'agents', Record<string, {
  enabled?: boolean; description?: string; role?: string;
}>>>;

export function commandHints(extensions: CommandExtensions, query: string) {
  const commands = [
    {input: '/goal ', description: '设置本轮执行目标'},
    {input: '/goal status', description: '查看当前执行目标'},
    {input: '/compact', description: '压缩已保存的对话上下文'},
    ...Object.entries(extensions.skills ?? {}).filter(([, item]) => item.enabled).map(([name, item]) =>
      ({input: `/skill ${name}\n`, description: item.description || '加载技能'})),
    ...Object.entries(extensions.agents ?? {}).filter(([, item]) => item.enabled).map(([name, item]) =>
      ({input: `/agent ${name}\n`, description: item.role || '委派子代理'})),
  ];
  return commands.filter(item => item.input.toLowerCase().startsWith(query.toLowerCase()));
}
type Tool = {id: string | number; name: string; status: string; source?: string; output?: string; duration?: number};
type Turn = {prompt: string; answer: string; tools: Tool[]; live: string; direct?: boolean; model?: string;
  checkpoint?: number; fallback?: boolean};
export type RollbackFile = {path: string; change: '新增' | '修改' | '删除'; conflict: boolean};

export function buildConversation(messages: Message[], events: SessionEvent[], active: boolean, messageIds: number[] = []) {
  const turns: Turn[] = [];
  const userTurns = new Map<number, number>();
  for (const [position, message] of messages.entries()) {
    if (message.role === 'user' && typeof message.content === 'string') {
      if (messageIds[position] !== undefined) userTurns.set(messageIds[position], turns.length);
      turns.push({prompt: message.content, answer: '', tools: [], live: ''});
    } else if (message.role === 'assistant' && typeof message.content === 'string') {
      const turn = turns.at(-1);
      if (turn) turn.answer += message.content;
    }
  }

  let index = -1;
  let pendingRun = false;
  const calls = new Map<string | number, Tool>();
  const runTurns = new Map<number, number>();
  const rolledBack = new Set<number>();
  for (const event of events) {
    if (event.kind === 'run_user_message') {
      const reference = event.data as {run: number; message: number};
      const turn = userTurns.get(reference.message);
      if (turn !== undefined) runTurns.set(reference.run, turn);
    }
    if (event.kind === 'rollback_applied') rolledBack.add((event.data as {run: number}).run);
  }
  for (const {seq, kind, data} of events) {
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
    const turn = turns[index];
    if (!turn) continue;
    if (kind === 'run_started') {
      const started = data as {direct_tool?: string; model?: string} | null;
      if (started?.model) turn.model = started.model;
      if (started?.direct_tool) {
        turn.direct = true;
        turn.answer = '';
      }
    } else if (kind === 'model_fallback') {
      turn.model = (data as {model: string}).model;
      turn.fallback = true;
    } else if (kind === 'round_checkpoint') {
      const run = (data as {run: number}).run;
      if (!rolledBack.has(run)) turn.checkpoint = run;
    } else if (kind === 'text' && !turn.direct) {
      turn.live += data as string;
    } else if (kind === 'tool_started' || kind === 'tool_finished') {
      const record = data as {id?: string; call_id?: string; name: string; status?: string; source?: string; output?: string; duration_ms?: number};
      const id = record.id ?? record.call_id ?? seq;
      const existing = calls.get(id);
      const report = {id, name: record.name, status: record.status ?? 'running', source: record.source ?? existing?.source,
        output: record.output, duration: record.duration_ms};
      if (existing) {
        Object.assign(existing, report);
      } else {
        calls.set(id, report);
        turn.tools.push(report);
      }
    }
  }
  const last = turns.at(-1);
  if (active && last?.live && last.live.startsWith(last.answer)) last.answer = last.live;
  return turns;
}

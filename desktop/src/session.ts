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
export type Snapshot = {task: Task; active: boolean; event_seq: number; messages: Message[]; approval: Approval | null};
export type SessionEvent = {seq: number; kind: string; data: unknown; run?: number | null};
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
type Turn = {prompt: string; answer: string; tools: Tool[]; live: string; direct?: boolean; model?: string};

export function buildConversation(messages: Message[], events: SessionEvent[], active: boolean) {
  const turns: Turn[] = [];
  for (const message of messages) {
    if (message.role === 'user' && typeof message.content === 'string') {
      turns.push({prompt: message.content, answer: '', tools: [], live: ''});
    } else if (message.role === 'assistant' && typeof message.content === 'string') {
      const turn = turns.at(-1);
      if (turn) turn.answer += message.content;
    }
  }

  let index = -1;
  let pendingRun = false;
  const calls = new Map<string | number, Tool>();
  for (const {seq, kind, data} of events) {
    if (kind === 'transport_submitted') {
      index++;
      pendingRun = true;
    } else if (kind === 'run_started') {
      if (!pendingRun) index++;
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

import type { SessionEvent } from './session';

export type ToolCall = {name: string; status: string; source?: string; duration?: number; output?: string;
  arguments?: Record<string, unknown>; stream?: string};
export const fileWriteTools = ['write_file', 'edit_file', 'create_docx', 'create_pptx'];

export function officeArtifacts(calls: ToolCall[]) {
  const files = new Map<string, {path: string; format: string}>();
  for (const call of calls) {
    if (call.source !== '内置' || call.status !== 'completed') continue;
    const raw = call.arguments?.path;
    if (typeof raw !== 'string') continue;
    const path = raw.replaceAll('\\', '/').replace(/^\.\//, '');
    if (!path || path.startsWith('/') || path.includes(':') || path.split('/').includes('..')) continue;
    const format = call.name === 'create_docx' && /\.docx$/i.test(path) ? 'Word'
      : call.name === 'create_pptx' && /\.pptx$/i.test(path) ? 'PowerPoint' : undefined;
    if (format) files.set(path, {path, format});
  }
  return [...files.values()];
}

type RecordedCall = ToolCall & {id: string | number; start: number; report: number};
type FileStatus = 'added' | 'edited' | 'deleted' | 'unreadable';
type DiffKind = 'hunk' | 'context' | 'addition' | 'deletion' | 'note';
type DiffLine = {kind: DiffKind; text: string; oldLine?: number; newLine?: number};
export type FileChange = {path: string; status: FileStatus; additions: number; deletions: number; lines: DiffLine[]};

export function parseReview(value: unknown) {
  const files: FileChange[] = [];
  let notice = '';
  if (typeof value !== 'string') return {files, notice};
  const statuses: Record<string, FileStatus> = {新增: 'added', 修改: 'edited', 删除: 'deleted', 无法读取: 'unreadable'};
  let file: FileChange | undefined;
  let oldLine = 0;
  let newLine = 0;
  let inHunk = false;
  for (const line of value.replace(/\r\n/g, '\n').split('\n')) {
    const header = /^(新增|修改|删除|无法读取) (.+)$/.exec(line);
    if (header) {
      file = {path: header[2], status: statuses[header[1]], additions: 0, deletions: 0, lines: []};
      files.push(file);
      inHunk = false;
      continue;
    }
    if (!line) continue;
    if (!file) {
      notice += (notice ? '\n' : '') + line;
      continue;
    }
    const hunk = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/.exec(line);
    if (hunk) {
      inHunk = true;
      oldLine = Number(hunk[1]);
      newLine = Number(hunk[2]);
      file.lines.push({kind: 'hunk', text: line});
    } else if (!inHunk && /^(---|\+\+\+) /.test(line)) {
      continue;
    } else if (inHunk && line[0] === '+') {
      file.additions++;
      file.lines.push({kind: 'addition', text: line.slice(1), newLine: newLine++});
    } else if (inHunk && line[0] === '-') {
      file.deletions++;
      file.lines.push({kind: 'deletion', text: line.slice(1), oldLine: oldLine++});
    } else if (inHunk && line[0] === ' ') {
      file.lines.push({kind: 'context', text: line.slice(1), oldLine: oldLine++, newLine: newLine++});
    } else {
      file.lines.push({kind: 'note', text: line === '\\ No newline at end of file' ? '文件末尾无换行' : line});
    }
  }
  return {files, notice};
}

export function parseCheck(value: unknown) {
  if (typeof value !== 'string' || !value) return;
  const text = value.replace(/\r\n/g, '\n');
  const first = text.indexOf('\n> ');
  const result = /^(?:(成功|失败) · 退出码 (-?\d+)|已取消)$/m.exec(text.slice(first + 3));
  if (first === -1 || !result) return {path: '', command: '', status: '', exitCode: undefined, output: text};
  const position = first + 3 + result.index;
  return {
    path: text.slice(0, first),
    command: text.slice(first + 3, position - 1),
    status: result[1] === '成功' ? 'completed' : result[1] === '失败' ? 'failed' : 'cancelled',
    exitCode: result[2] === undefined ? undefined : Number(result[2]),
    output: text.slice(position + result[0].length + 1),
  };
}

type ActivityEntry = {seq: number; status: string} & (
  {type: 'tool'; tool: ToolCall} |
  {type: 'run' | 'permission' | 'state' | 'skill'; label: string; detail?: string; metadata?: string; output?: string}
);

const permissionOutcomes: Record<string, [status: string, label: string]> = {
  reused: ['approved', '沿用本轮批准'], approved_request: ['approved', '批准本轮同一操作'],
  reused_test: ['approved', '沿用已记住的测试批准'], approved_test: ['approved', '批准并记住此测试命令'],
  approved_mode: ['approved', '按权限模式自动批准'],
  approved: ['approved', '批准本次操作'], denied: ['denied', '用户拒绝'],
  allowed: ['approved', '自动允许'], blocked: ['denied', '规则拦截'], escalate: ['running', '需要审批'],
};
const permissionReasons: Record<string, string> = {
  policy_denied: '项目规则拒绝', policy_blocked: '工具动作不可用或未授权', never: '超出项目工具权限',
  invalid_resource: '资源无效', preparation_failed: '准备操作失败', approval_unavailable: '无法请求审批',
};
const permissionModes: Record<string, string> = {assist: '辅助模式', full: '完全访问模式'};
const runStatuses: Record<string, string> = {
  运行中: 'running', 等待审批: 'pending', 已完成: 'completed', 失败: 'failed', 已停止: 'cancelled', 已中断: 'cancelled', 已暂停: 'paused', 已拒绝: 'denied',
};

function toolCalls(events: SessionEvent[]) {
  const calls = new Map<string | number, RecordedCall>();
  for (const {seq, kind, data} of events) {
    if (kind === 'tool_output') {
      const {id, text} = data as {id: string; text: string};
      const call = calls.get(id);
      if (call) call.stream = (call.stream ?? '') + text;
      continue;
    }
    if (kind !== 'tool_started' && kind !== 'tool_finished') continue;
    const record = data as {id?: string; call_id?: string; name?: string; status?: string; source?: string;
      arguments?: Record<string, unknown>; output?: string; duration_ms?: number};
    if (!record?.name) continue;
    const id = record.id ?? record.call_id ?? seq;
    const call = calls.get(id);
    calls.set(id, {id, start: call?.start ?? seq, report: seq, name: record.name, status: record.status ?? 'running',
      source: record.source ?? call?.source, arguments: record.arguments ?? call?.arguments,
      output: record.output || call?.stream || record.output, stream: call?.stream, duration: record.duration_ms});
  }
  return Array.from(calls.values());
}

export function latestToolEvents(events: SessionEvent[]) {
  const start = events.findLastIndex(event => event.kind === 'run_started' || event.kind === 'transport_submitted');
  return start === -1 ? events : events.slice(start);
}

export function toolActivitySummary(events: SessionEvent[]) {
  const tool = toolCalls(latestToolEvents(events)).findLast(call => call.status === 'running');
  if (!tool) return '处理中';
  if (tool.name === 'read_file') return '读取文件';
  if (tool.name === 'search' || tool.name === 'find_files') return '搜索代码';
  if (tool.name === 'run_tests') return '运行测试';
  if (tool.name === 'run_command') {
    const command = toolSummary(tool);
    return /(?:^|\s)(?:pytest|vitest|jest|ctest|unittest|test|go test)(?:\s|$)/.test(command) ? '运行测试' : '执行命令';
  }
  if (tool.name === 'list_files') return '读取目录';
  if (tool.name === 'create_docx') return '撰写 Word 文档';
  if (tool.name === 'create_pptx') return '制作演示文稿';
  if (fileWriteTools.includes(tool.name)) return '修改文件';
  return `调用 ${tool.name}`;
}

export function groupedToolCalls(events: SessionEvent[]) {
  const groups: RecordedCall[][] = [];
  let lastRun = 0;
  const boundaries = events.filter(event => event.kind === 'run_started');
  let nextRun = 0;
  for (const tool of toolCalls(events)) {
    while (nextRun < boundaries.length && boundaries[nextRun].seq < tool.start) nextRun++;
    const group = groups.at(-1);
    if (lastRun === nextRun && group?.[0].name === tool.name) group.push(tool);
    else groups.push([tool]);
    lastRun = nextRun;
  }
  return groups;
}

export function toolSummary(tool: ToolCall) {
  const {name, arguments: args, output} = tool;
  if (name === 'run_command' || name === 'run_tests') {
    return String(args?.command ?? parseCheck(output)?.command ?? '');
  }
  const target = [args?.path, args?.query ?? args?.pattern ?? args?.url ?? args?.title]
    .filter(value => typeof value === 'string').join(' · ');
  if (name === 'read_file' && output) {
    const lines = output.split('\n').filter(line => /^\d+:/.test(line)).length;
    if (lines) return [target, `${lines} 行`].filter(Boolean).join(' · ');
  }
  return target;
}

export function activityEntries(events: SessionEvent[]): ActivityEntry[] {
  const calls = new Map(toolCalls(events).map(tool => [tool.report, tool]));
  const entries: ActivityEntry[] = [];
  for (let index = events.length - 1; index >= 0; index--) {
    const {seq, kind, data} = events[index];
    const record = data && typeof data === 'object' ? data as Record<string, unknown> : {};
    const field = (key: string) => typeof record[key] === 'string' ? record[key] : undefined;
    const name = field('name');
    if ((kind === 'tool_started' || kind === 'tool_finished') && name) {
      const tool = calls.get(seq);
      if (tool) entries.push({seq, type: 'tool', status: tool.status, tool});
    } else if (kind === 'tool_permission' && name) {
      const decision = field('decision');
      const outcome = decision === 'blocked' ? decision : field('approval') ?? decision;
      const [status, label] = permissionOutcomes[outcome ?? ''] ?? ['', '权限判定'];
      entries.push({seq, type: 'permission', status, label, detail: field('resource'),
        metadata: [name, permissionModes[field('permission_mode') ?? ''], permissionReasons[field('reason') ?? '']]
          .filter(Boolean).join(' · ')});
    } else if (kind === 'run_started') {
      entries.push({seq, type: 'run', status: '', label: '开始执行', detail: field('model')});
    } else if (kind === 'skill_activated' && name) {
      const status = field('status') === 'failed' ? 'failed' : 'completed';
      entries.push({seq, type: 'skill', status, label: 'Skill', detail: name,
        metadata: `${field('trigger') === 'explicit' ? '用户选择' : '自动匹配'} · ${status === 'failed' ? '加载失败' : '已加载'}`,
        output: field('description')});
    } else if (kind === 'tool' && name?.startsWith('Skill/')) {
      entries.push({seq, type: 'skill', status: 'completed', label: 'Skill 已加载', detail: name.slice(6), output: field('summary')});
    } else if (kind === 'state') {
      const label = field('status');
      if (label) entries.push({seq, type: 'state', status: runStatuses[label] ?? '', label, detail: field('detail')});
    } else if (kind === 'transport_approval_requested') {
      const description = field('description');
      entries.push({seq, type: 'permission', status: 'pending', label: '等待权限确认', detail: description?.split('\n')[0],
        output: description?.includes('\n') ? description : undefined});
    } else if (kind === 'approval_decision' && typeof data === 'string') {
      entries.push({seq, type: 'permission', status: data === '拒绝' ? 'denied' : 'approved', label: data});
    } else if (kind === 'transport_error' && typeof data === 'string') {
      entries.push({seq, type: 'state', status: 'failed', label: '执行失败', detail: data});
    }
  }
  return entries.reverse();
}

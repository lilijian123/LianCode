import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { Activity, BookOpen, Check, ChevronDown, CircleAlert, FileCheck2, FileMinus2, FilePenLine, FilePlus2,
  FileQuestionMark, FileSearch, FileText, Presentation, GitCompareArrows, LoaderCircle, Play, ShieldCheck, Terminal, Wrench, X } from 'lucide-react';
import { activityEntries, groupedToolCalls, latestToolEvents, parseCheck, parseReview, toolSummary } from './activity-data';
import type { FileChange, ToolCall } from './activity-data';
import type { SessionEvent } from './session';
import './activity.css';

const toolLabels: Record<string, string> = {
  running: '运行中', completed: '完成', failed: '错误', denied: '已拒绝', cancelled: '已取消',
};
const elapsed = (ms: number) => ms >= 1000 ? `${(ms / 1000).toFixed(1)}s` : `${ms}ms`;

export function toolStatus(status: string) {
  return toolLabels[status] ?? status;
}

const toolDisplay = {
  run_command: {icon: Terminal, label: '命令'}, run_tests: {icon: Terminal, label: '测试'},
  read_file: {icon: BookOpen, label: '读取'}, list_files: {icon: FileSearch, label: '目录'},
  find_files: {icon: FileSearch, label: '查找'}, search: {icon: FileSearch, label: '搜索'},
  write_file: {icon: FilePenLine, label: '写入'}, edit_file: {icon: FilePenLine, label: '编辑'},
  create_docx: {icon: FileText, label: 'Word 文档'}, create_pptx: {icon: Presentation, label: '演示文稿'},
  diff_preview: {icon: GitCompareArrows, label: '差异'},
} satisfies Record<string, {icon: typeof Terminal; label: string}>;

function ToolStatusIcon({status}: {status: string}) {
  const Icon = status === 'completed' ? Check : status === 'running' ? LoaderCircle : X;
  return <span className="tool-status-glyph" key={status} data-status={status} aria-hidden="true"><Icon size={13}/></span>;
}

export function ToolCallCard({tool, compact = false}: {tool: ToolCall; compact?: boolean}) {
  const [visited, setVisited] = useState(false);
  const {name, source, status, duration} = tool;
  const output = tool.output || tool.stream;
  const {icon: Icon, label} = toolDisplay[name as keyof typeof toolDisplay] ?? {icon: Wrench, label: name};
  const summary = toolSummary(tool);
  const parameters = tool.arguments ?? (parseCheck(output)?.command ? {command: parseCheck(output)?.command} : undefined);
  return <details className={`activity-card tool-call ${compact ? 'tool-pill' : ''}`} data-tool-state={status}
    onToggle={event => {if (event.currentTarget.open) setVisited(true);}}>
    <summary className="activity-card-row" title={[name, source, summary, toolStatus(status)].filter(Boolean).join(' · ')}>
      {!compact && <span className="activity-glyph" aria-hidden="true"><Icon size={15}/></span>}
      {compact && <span className="activity-status" data-status={status} aria-label={toolStatus(status)}><ToolStatusIcon status={status}/></span>}
      <span className="activity-name" title={summary || label}>{label}{summary && <code> · {summary}</code>}</span>
      {!compact && <span className="activity-status" data-status={status}><ToolStatusIcon status={status}/>{toolStatus(status)}</span>}
      {duration !== undefined && <span className="activity-time">{elapsed(duration)}</span>}
      <ChevronDown className="activity-chevron" size={14} aria-hidden="true"/>
    </summary>
    {visited && parameters && Object.keys(parameters).length > 0 && <pre className="activity-raw activity-arguments" tabIndex={0}
      aria-label="工具参数">{JSON.stringify(parameters, null, 2)}</pre>}
    {visited && output && <pre className="activity-raw" tabIndex={0} aria-label="工具输出">{output}</pre>}
    {visited && !output && !parameters && <p className="muted activity-empty">暂无输出</p>}
  </details>;
}

export function TurnTools({tools}: {tools: (ToolCall & {id: string | number})[]}) {
  const groups: typeof tools[] = [];
  for (const tool of tools) {
    const last = groups.at(-1);
    if (last?.[0].name === tool.name && last[0].source === tool.source) last.push(tool);
    else groups.push([tool]);
  }
  return <div className="turn-tools" aria-label="本轮工具">
    {groups.map(group => {
      const [first] = group;
      if (group.length === 1) return <ToolCallCard key={first.id} tool={first} compact/>;
      const status = group.some(tool => tool.status === 'running') ? 'running'
        : group.find(tool => tool.status !== 'completed')?.status ?? 'completed';
      const target = toolSummary(first);
      const duration = group.reduce((sum, tool) => sum + (tool.duration ?? 0), 0);
      return <details className="activity-card tool-pill" key={first.id} data-tool-state={status}>
        <summary className="activity-card-row" title={target || first.name}>
          <span className="activity-status" aria-label={toolStatus(status)} data-status={status}><ToolStatusIcon status={status}/></span>
          <span className="activity-name">{toolDisplay[first.name as keyof typeof toolDisplay]?.label ?? first.name} ×{group.length}
            {target && <code> · {target}</code>}</span>
          {group.every(tool => tool.duration !== undefined) && <span className="activity-time">{elapsed(duration)}</span>}
          <ChevronDown className="activity-chevron" size={14}/>
        </summary>
        <div className="tool-group-cards">{group.map(tool => <ToolCallCard key={tool.id} tool={tool} compact/>)}</div>
      </details>;
    })}
  </div>;
}

function LiveToolOutput({output, label}: {output: string; label: string}) {
  const scroll = useRef<HTMLPreElement>(null);
  const follow = useRef(true);
  useLayoutEffect(() => {
    if (follow.current && scroll.current) scroll.current.scrollTop = scroll.current.scrollHeight;
  }, [output]);
  return <section className="live-tool-output" aria-label="实时终端输出">
    <header><Terminal size={14} aria-hidden="true"/><code title={label}>{label}</code></header>
    <pre className="activity-raw" ref={scroll} tabIndex={0} onScroll={event => {
      const {scrollHeight, scrollTop, clientHeight} = event.currentTarget;
      follow.current = scrollHeight - scrollTop - clientHeight < 10;
    }}>{output}</pre>
  </section>;
}

export function ToolTranscript({events, live = false}: {events: SessionEvent[]; live?: boolean}) {
  const groups = groupedToolCalls(live ? latestToolEvents(events) : events);
  const streamed = live ? groups.flat().filter(tool => tool.stream) : [];
  const running = streamed.filter(tool => tool.status === 'running');
  const streaming = running.length ? running : streamed.slice(-1);
  return groups.length ? <div className="tool-transcript">
    {streaming.map(tool => <LiveToolOutput key={tool.id} label={toolSummary(tool) || tool.name} output={tool.stream!}/>)}
    {groups.map(([first, ...rest]) => {
      if (!rest.length) return <ToolCallCard key={first.id} tool={first}/>;
      const {icon: Icon, label} = toolDisplay[first.name as keyof typeof toolDisplay] ?? {icon: Wrench, label: first.name};
      return <details className="activity-card tool-call-group" key={first.id}>
        <summary className="activity-card-row">
          <span className="activity-glyph" aria-hidden="true"><Icon size={15}/></span>
          <strong className="activity-name">{first.name === 'read_file' ? `读取 ${rest.length + 1} 个文件` : `${label} · ${rest.length + 1} 次`}</strong>
          <ChevronDown className="activity-chevron" size={14} aria-hidden="true"/>
        </summary>
        <div className="tool-group-cards">
          {[first, ...rest].map(tool => <ToolCallCard key={tool.id} tool={tool}/>)}
        </div>
      </details>;
    })}
  </div> : <p className="muted activity-empty">暂无工具调用。</p>;
}

export function LiveToolPanel({open, events, close, openActivity}: {
  open: boolean; events: SessionEvent[]; close: () => void; openActivity: () => void;
}) {
  const [retained, setRetained] = useState(open);
  useEffect(() => {
    if (open) {
      setRetained(true);
      return;
    }
    const timer = window.setTimeout(() => setRetained(false), 180);
    return () => window.clearTimeout(timer);
  }, [open]);
  return <div id="live-tool-panel" className="live-tool-reveal" data-open={open} inert={!open}>
    <div className="live-tool-clip">
      {(open || retained) && <section className="live-tool-panel" aria-label="实时工具详情">
        <header><strong><Terminal size={15}/> 实时工具详情</strong>
          <button className="secondary-button" onClick={openActivity}>查看全部工具调用</button>
          <button className="icon-button" aria-label="关闭工具详情" onClick={close}><X size={15}/></button>
        </header>
        <ToolTranscript events={events} live/>
      </section>}
    </div>
  </div>;
}

const fileLabels = {
  added: {icon: FilePlus2, label: '新增'}, edited: {icon: FilePenLine, label: '修改'},
  deleted: {icon: FileMinus2, label: '删除'}, unreadable: {icon: FileQuestionMark, label: '无法读取'},
};

function FileChangeCard({file}: {file: FileChange}) {
  const [expanded, setExpanded] = useState(false);
  const {path, status, additions, deletions, lines} = file;
  const {icon: Icon, label} = fileLabels[status];
  const split = path.lastIndexOf('/');
  const filename = path.slice(split + 1);
  const heading = <>
    <span className="activity-glyph" data-status={status} aria-hidden="true"><Icon size={15}/></span>
    <span className="review-file" title={path}>
      <code className="activity-name">{filename}</code>
      {split !== -1 && <small>{path.slice(0, split + 1)}</small>}
    </span>
    <span className="activity-status" data-status={status}>{label}</span>
    {(additions > 0 || deletions > 0) && <span className="review-counts">
      {additions > 0 && <span data-status="added" aria-label={`新增 ${additions} 行`}>+{additions}</span>}
      {deletions > 0 && <span data-status="deleted" aria-label={`删除 ${deletions} 行`}>−{deletions}</span>}
    </span>}
  </>;
  return lines.length ? <details className="activity-card review-change" onToggle={event => setExpanded(event.currentTarget.open)}>
    <summary className="activity-card-row">{heading}<ChevronDown className="activity-chevron" size={14} aria-hidden="true"/></summary>
    {expanded && <div className="review-diff" tabIndex={0} aria-label={`${path} 的文件差异`}>
      <table aria-label="旧行号、新行号和变更内容"><tbody>
        {lines.map(({kind, text, oldLine, newLine}, index) => kind === 'hunk' || kind === 'note'
          ? <tr key={index} data-kind={kind}><td colSpan={4}>{text}</td></tr>
          : <tr key={index} data-kind={kind}>
            <td>{oldLine}</td><td>{newLine}</td><td>{kind === 'addition' ? '+' : kind === 'deletion' ? '−' : ' '}</td><td>{text || ' '}</td>
          </tr>)}
      </tbody></table>
    </div>}
  </details> : <div className="activity-card review-change activity-card-row">{heading}</div>;
}

function RawOutput({output}: {output: string}) {
  return <details className="activity-output">
    <summary><ChevronDown className="activity-chevron" size={13} aria-hidden="true"/> 原始输出</summary>
    <pre className="activity-raw">{output}</pre>
  </details>;
}

export function FileReview({events}: {events: SessionEvent[]}) {
  const latestRun = events.findLast(event => event.kind === 'run_started')?.seq ?? 0;
  const runEvents = events.filter(event => event.seq >= latestRun);
  const {files, notice} = parseReview(runEvents.findLast(event => event.kind === 'review')?.data);
  const checks = runEvents.filter(event => event.kind === 'check').flatMap(event => {
    const result = parseCheck(event.data);
    return result ? [{...result, seq: event.seq}] : [];
  });
  return <>
    <h2><GitCompareArrows size={16}/> 文件变更{files.length > 0 && <small>{files.length} 个文件</small>}</h2>
    {notice && <p className="muted activity-empty">{notice}</p>}
    {files.map(file => <FileChangeCard file={file} key={`${latestRun}:${file.path}`}/>)}
    {!files.length && !notice && <p className="muted activity-empty">暂无可审阅的变更。</p>}
    <h2 className="check-heading"><FileCheck2 size={16}/> 检查结果</h2>
    {checks.length > 0 ? checks.map(({seq, path, command, status, exitCode, output}) =>
      <article className="activity-card review-check" key={seq}>
        <header className="activity-card-row">
          <span className="activity-glyph" aria-hidden="true"><Terminal size={15}/></span>
          <strong className="activity-name">命令检查</strong>
          {status && <span className="activity-status" data-status={status}>{toolStatus(status)}</span>}
          {exitCode !== undefined && <span className="activity-time">退出码 {exitCode}</span>}
        </header>
        {command && <code className="review-command">{command}</code>}
        {path && <p className="review-check-path" title={path}>{path}</p>}
        {output.trim() && <RawOutput output={output}/>}
      </article>) : <p className="muted activity-empty">未运行检查。</p>}
  </>;
}

export function ExecutionActivity({events}: {events: SessionEvent[]}) {
  const entries = activityEntries(events).filter(entry => entry.type !== 'tool');
  return <>
    <h2><Wrench size={16}/> 全部工具调用</h2>
    <ToolTranscript events={events}/>
    <h2><Activity size={16}/> 执行活动</h2>
    {entries.length ? <ol className="activity-timeline">
      {entries.map(entry => {
        const Icon = entry.type === 'permission' ? ShieldCheck : entry.type === 'run' ? Play : entry.type === 'skill' ? BookOpen
          : entry.status === 'failed' ? CircleAlert : Activity;
        return <li key={entry.seq} data-status={entry.status}>
          <article>
            <div className="activity-event-title"><Icon size={14} aria-hidden="true"/><strong>{entry.label}</strong></div>
            {entry.metadata && <p className="activity-event-meta">{entry.metadata}</p>}
            {entry.detail && <p className="activity-event-detail">{entry.detail}</p>}
            {entry.output && <RawOutput output={entry.output}/>}
          </article>
        </li>;
      })}
    </ol> : <p className="muted activity-empty">暂无执行活动。</p>}
  </>;
}

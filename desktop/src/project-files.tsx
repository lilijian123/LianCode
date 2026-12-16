import {DropdownMenu} from './overlays';
import {useEffect, useMemo, useState} from 'react';
import {ChevronDown, ChevronRight, File, FileText, Folder, Presentation, RefreshCw, X} from 'lucide-react';
import {fileWriteTools, officeArtifacts, parseReview} from './activity-data';
import type {FileChange, ToolCall} from './activity-data';
import type {WorkbenchRequest} from './onboarding';
import type {SessionEvent} from './session';

type GitStatus = 'M' | 'A' | 'D' | 'U';
type FileEntry = {path: string; status: GitStatus | null};
type Directory = {dirs: Map<string, Directory>; files: FileEntry[]};
export type FilePreview = {path: string; content: string; truncated: boolean; deleted?: boolean;
  changed?: [number, number][]; diff?: string; office?: {format: 'docx' | 'pptx'; size: number; location: string}};

export function OfficeArtifacts({tools, open}: {tools: ToolCall[]; open: (path: string) => void}) {
  const files = officeArtifacts(tools);
  if (!files.length) return null;
  return <div className="office-artifacts" aria-label="生成的办公文件">
    {files.map(({path, format}) => <button key={path} type="button" title={path} onClick={() => open(path)}>
      {format === 'Word' ? <FileText size={18}/> : <Presentation size={18}/>}
      <span>{path}</span><small>预览</small>
    </button>)}
  </div>;
}

const gitStatus = {M: '已修改', A: '已暂存新增', D: '已删除', U: '未跟踪'};

export function roundChanges(events: SessionEvent[]) {
  const run = events.findLast(event => event.kind === 'run_started');
  if (!run) return new Map<string, FileChange | null>();
  const review = events.findLast(event => event.seq > run.seq && event.kind === 'review');
  if (review) return new Map<string, FileChange | null>(parseReview(review.data).files
    .filter(item => item.status !== 'unreadable').map(item => [item.path, item]));
  const changes = new Map<string, FileChange | null>();
  for (const event of events) {
    if (event.seq <= run.seq || event.kind !== 'tool_finished') continue;
    const call = event.data as {name: string; status: string; arguments?: {path?: string}};
    if (call.status === 'completed' && fileWriteTools.includes(call.name) && typeof call.arguments?.path === 'string') {
      changes.set(call.arguments.path.replaceAll('\\', '/').replace(/^\.\//, ''), null);
    }
  }
  return changes;
}

export function ProjectFiles({project, request, changes, revision, open}: {project: string; request: WorkbenchRequest;
  changes: Map<string, FileChange | null>; revision: number; open: (path: string) => void}) {
  const [files, setFiles] = useState<FileEntry[]>([]);
  const [expanded, setExpanded] = useState(new Set<string>());
  const [refresh, setRefresh] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  useEffect(() => {
    let current = true;
    setLoading(true);
    setError('');
    request<{files: FileEntry[]}>({op: 'project_files', project}).then(result => {
      if (current) setFiles(result.files);
    }).catch(error => {
      if (current) setError(error instanceof Error ? error.message : String(error));
    }).finally(() => {
      if (current) setLoading(false);
    });
    return () => {current = false;};
  }, [project, request, revision, refresh]);

  const tree = useMemo(() => {
    const entries = new Map(files.map(item => [item.path, item]));
    for (const path of changes.keys()) if (!entries.has(path)) entries.set(path, {path, status: null});
    const root: Directory = {dirs: new Map(), files: []};
    for (const item of entries.values()) {
      let dir = root;
      for (const part of item.path.split('/').slice(0, -1)) {
        if (!dir.dirs.has(part)) dir.dirs.set(part, {dirs: new Map(), files: []});
        dir = dir.dirs.get(part)!;
      }
      dir.files.push(item);
    }
    return root;
  }, [files, changes]);

  function branch(directory: Directory, prefix = '') {
    return <ul>
      {[...directory.dirs.entries()].sort(([a], [b]) => a.localeCompare(b)).map(([name, dir]) => {
        const path = prefix + name;
        const isOpen = expanded.has(path);
        return <li key={path}>
          <button type="button" className="file-tree-row" aria-expanded={isOpen} onClick={() => setExpanded(previous => {
            const next = new Set(previous);
            if (next.has(path)) next.delete(path);
            else next.add(path);
            return next;
          })}>{isOpen ? <ChevronDown size={13}/> : <ChevronRight size={13}/>}<Folder size={14}/><span>{name}</span></button>
          {isOpen && branch(dir, path + '/')}
        </li>;
      })}
      {directory.files.map(item => <li key={item.path}><button type="button" className="file-tree-row" title={item.path}
        onClick={() => open(item.path)}><File size={14}/><span>{item.path.split('/').at(-1)}</span>
        {item.status && <small data-git={item.status} title={gitStatus[item.status]}>{item.status}</small>}
        {changes.has(item.path) && <small className="agent-file" title="本轮 Agent 修改">Agent</small>}
      </button></li>)}
    </ul>;
  }

  return <section className="project-files" aria-label="项目文件树">
    <header><h2>文件</h2><button type="button" title="刷新文件树" aria-label="刷新文件树" className="icon-button"
      onClick={() => setRefresh(value => value + 1)}><RefreshCw size={15}/></button></header>
    {error && <p className="feedback" role="alert">{error}</p>}
    {loading && !files.length && <p className="muted" role="status">读取中</p>}
    {!loading && !error && !tree.files.length && !tree.dirs.size && <p className="muted">暂无文件</p>}
    {branch(tree)}
  </section>;
}

export function FilePreviewDialog({file, agent, open, close, quote}: {file: FilePreview; agent?: FileChange | null;
  open?: (editor: 'code' | 'default') => Promise<void>; close: () => void; quote?: () => void}) {
  const [error, setError] = useState('');
  const [showDiff, setShowDiff] = useState(false);
  const [copied, setCopied] = useState('');
  async function copyLocation() {
    if (!file.office) return;
    setError('');
    try {
      await navigator.clipboard.writeText(file.office.location);
      setCopied(file.office.location);
    } catch {
      setCopied('');
      setError('无法使用剪贴板，请选中下方路径手动复制。');
    }
  }
  const agentLines = new Set(agent?.lines.filter(line => line.kind === 'addition').map(line => line.newLine));
  return <div className="modal-backdrop"><section className="modal project-file-modal" role="dialog"
    aria-modal="true" aria-labelledby="project-file-title">
    <header className="modal-header"><h2 id="project-file-title">{file.path}</h2>
      <button type="button" className="icon-button" aria-label="关闭工作区文件" onClick={close}><X size={18}/></button>
    </header>
    <div className="file-preview-actions">
      {file.deleted && <small title="显示删除前内容">已删除</small>}
      {file.truncated && <small title="仅显示文件开头 60,000 个字符">已截断</small>}
      {file.office && <>
        <small>{file.office.format === 'docx' ? 'Word 文档' : 'PowerPoint 演示文稿'} · {Math.ceil(file.office.size / 1024)} KB · 正文预览</small>
        {open && <button type="button" className="primary-button" onClick={() => {
          setError('');
          void open('default').catch(error => setError(error instanceof Error ? error.message : String(error)));
        }}>用默认应用打开</button>}
        {quote && <button type="button" className="secondary-button" title="将下方正文附加到当前草稿，不会自动发送或附带原件"
          onClick={() => {
            try {quote();} catch (error) {setError(error instanceof Error ? error.message : String(error));}
          }}>引用正文到草稿</button>}
        <button type="button" className="secondary-button" onClick={() => void copyLocation()}>
          {copied === file.office.location ? '路径已复制' : '复制路径'}
        </button>
      </>}
      {!file.office && !file.deleted && open && <DropdownMenu label="打开方式" trigger="打开方式"
        items={([['code', '在 VS Code 中打开'], ['default', '在默认编辑器中打开']] as const).map(([editor, label]) =>
          ({value: editor, label, icon: <File size={15}/>, run: () => {
            setError('');
            void open(editor).catch(error => setError(error instanceof Error ? error.message : String(error)));
          }}))}/>}
      {!file.office && (file.diff || agent?.lines.length) ? <button type="button" className="secondary-button" aria-pressed={showDiff}
        onClick={() => setShowDiff(value => !value)}>{showDiff ? '代码' : '差异'}</button> : null}
    </div>
    {error && <p className="feedback" role="alert">{error}</p>}
    {file.office ? <>
      <small className="office-location" title="文件路径">{file.office.location}</small>
      <pre className="office-preview" aria-label="办公文件正文" tabIndex={0}>{file.content || '没有可预览的正文'}</pre>
    </> : showDiff ? <pre tabIndex={0} aria-label="文件差异">{(file.diff ? file.diff.trimEnd().split('\n') :
      agent?.lines.map(line => (line.kind === 'addition' ? '+' : line.kind === 'deletion' ? '-' : '') + line.text))
      ?.map((line, i) => <span className="file-preview-line" key={i}
        data-change={line.startsWith('+') ? 'added' : line.startsWith('-') ? 'deleted' : undefined}>{line}{'\n'}</span>)}</pre>
      : <pre tabIndex={0} aria-label="只读代码预览">{file.content.replace(/\r?\n$/, '').split(/\r?\n/).map((line, i) => {
        const number = i + 1;
        const changed = agentLines.has(number) || file.changed?.some(([start, end]) => start <= number && number <= end);
        return <span className="file-preview-line" key={i} data-change={changed ? file.deleted ? 'deleted' : 'added' : undefined}>
          <span className="file-line-number" aria-hidden="true">{number}</span>{line}{'\n'}</span>;
      })}</pre>}
  </section></div>;
}

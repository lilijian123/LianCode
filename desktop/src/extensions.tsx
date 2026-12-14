import { useEffect, useState } from 'react';
import type { FormEvent, ReactNode } from 'react';
import { Pencil, Plus, X } from 'lucide-react';
import {SearchToggle} from './compact-controls';
import {ConfirmDialog} from './overlays';
import {memoryLabel, memoryReadOnly, type ProjectMemory as Memory} from './project-memory';

type DesktopRequest = <T extends object = object>(operation: Record<string, unknown>) => Promise<T>;
type PanelProps = {request: DesktopRequest; close: () => void};
type Category = 'skills' | 'mcp' | 'agents';
type Extension = {enabled: boolean; description?: string; body?: string; role?: string;
  endpoint?: string; tools?: string[] | {name: string}[]};
type ExtensionList = {extensions: Record<Category, Record<string, Extension>>; tools: string[]};
const labels: Record<Category, string> = {skills: 'Skill', mcp: 'MCP 连接', agents: '子代理'};
const fields = {
  skills: [['description', '用途'], ['body', 'Markdown 指令正文']],
  mcp: [['endpoint', 'Streamable HTTP 端点']],
  agents: [['role', '职责与指令']],
} as const;
const blankExtension: Extension = {enabled: true};
const blankMemory = {title: '', body: '', enabled: true, pinned: false, source: '手动'};
const textAreaStyle = {width: '100%', resize: 'vertical', background: 'var(--bg-surface)', color: 'var(--text)',
  border: '1px solid var(--border-subtle)', borderRadius: 7, padding: 8, marginTop: 3, fontSize: 13} as const;

function ManagementDialog({title, close, busy, children}: {
  title: string; close: () => void; busy: boolean; children: ReactNode;
}) {
  return <div className="modal-backdrop" onMouseDown={event => {if (event.target === event.currentTarget && !busy) close();}}>
    <section className="modal" role="dialog" aria-modal="true" aria-labelledby="management-title"
      onKeyDown={event => {if (event.key === 'Escape' && !event.defaultPrevented && !busy) close();}}>
      <header className="modal-header">
        <h2 id="management-title">{title}</h2>
        <button type="button" className="icon-button" aria-label="关闭" onClick={close} disabled={busy}><X size={19}/></button>
      </header>
      {children}
    </section>
  </div>;
}

export function ExtensionsPanel({request, close, project, task}: PanelProps & {
  project: string | null; task: number | null;
}) {
  const [catalog, setCatalog] = useState<ExtensionList | null>(null);
  const [category, setCategory] = useState<Category>('skills');
  const [selected, setSelected] = useState('');
  const [name, setName] = useState('');
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [editing, setEditing] = useState(false);
  const [record, setRecord] = useState<Extension>(blankExtension);
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState('');
  const entries = catalog?.extensions[category];
  const chosenTools = category === 'agents' ? (record.tools as string[] | undefined) ?? [] : [];
  const discovered = (entries?.[selected]?.tools as {name: string}[] | undefined) ?? [];

  useEffect(() => {
    let current = true;
    request<ExtensionList>({op: 'list_extensions', project, task}).then(data => {
      if (current) setCatalog(data);
    }).catch(error => {if (current) setFeedback(String(error.message ?? error));});
    return () => { current = false; };
  }, [request, project, task]);

  function select(value: string) {
    setEditing(false);
    setSelected(value);
    setName(value);
    setRecord(entries?.[value] ?? blankExtension);
    setFeedback('');
  }

  async function change(op: string) {
    setBusy(true);
    setFeedback('');
    try {
      const nextName = op === 'save_extension' ? name.trim() : selected;
      const result = await request<{message?: string}>({op, category, name: nextName,
        ...(op === 'save_extension' ? {record: category === 'agents' ? {...record, tools: chosenTools} : record,
          editing: Boolean(selected)} : {})});
      const updated = await request<ExtensionList>({op: 'list_extensions', project, task});
      setCatalog(updated);
      if (op !== 'test_mcp') {
        const next = op === 'delete_extension' ? '' : nextName;
        setEditing(false);
        setSelected(next);
        setName(next);
        setRecord(updated.extensions[category][next] ?? blankExtension);
      }
      setFeedback(result.message ?? (op === 'delete_extension' ? '已删除' : '已保存'));
    } catch (error) {
      setFeedback(error instanceof Error ? error.message : String(error));
    } finally {
      setBusy(false);
    }
  }

  return <ManagementDialog title="扩展配置" close={close} busy={busy}>
    <div className="pane-tabs" aria-label="扩展类型">
      {(Object.keys(labels) as Category[]).map(value => <button key={value} type="button" disabled={busy}
        className={value === category ? 'selected' : ''} aria-pressed={value === category}
        onClick={() => {setCategory(value); select('');}}>{labels[value]}</button>)}
    </div>
    {entries && <>
      <div className="model-list">
        {Object.keys(entries).map(key => <button key={key} type="button" disabled={busy}
          className={key === selected ? 'selected' : ''} onClick={() => select(key)}>{key}</button>)}
        <button type="button" disabled={busy} onClick={() => {select(''); setEditing(true);}}><Plus size={14}/> 新建{labels[category]}</button>
      </div>
      {selected && !editing && <div className="compact-panel-row"><strong>{selected}</strong>
        <small>{record.enabled ? '启用' : '停用'}</small>
        {category === 'mcp' && <details><summary>工具 {discovered.length}</summary>{discovered.map(tool => <p key={tool.name}>{tool.name}</p>)}</details>}
        <button type="button" className="icon-button" title="编辑扩展" aria-label="编辑扩展" onClick={() => setEditing(true)}><Pencil size={15}/></button>
      </div>}
      {editing && <form className="connection-form" onSubmit={event => {event.preventDefault(); void change('save_extension');}}>
        <fieldset disabled={busy}>
          {selected ? <div className="setting-value"><span>名称</span><strong>{name}</strong></div> : <label>名称<input autoFocus required pattern="[A-Za-z0-9_\-]{1,30}"
            maxLength={30} placeholder="最多 30 个字母、数字、下划线或连字符"
            value={name} onChange={event => setName(event.target.value)}/></label>}
          {fields[category].map(([field, label]) => <label key={field}>{label}
            {field === 'body' || field === 'role' ? <textarea style={textAreaStyle} rows={5} required value={record[field] ?? ''}
              onChange={event => setRecord({...record, [field]: event.target.value})}/>
              : <input required type={field === 'endpoint' ? 'url' : 'text'} value={record[field] ?? ''}
                onChange={event => setRecord({...record, [field]: event.target.value})}/>}
          </label>)}
          <label className="checkbox-field"><input type="checkbox" role="switch" checked={record.enabled}
            onChange={event => setRecord({...record, enabled: event.target.checked})}/>启用</label>
          {category === 'agents' && <details className="advanced">
            <summary>允许使用的工具（已选 {chosenTools.length} 项）</summary>
            {[...new Set([...(catalog?.tools ?? []), ...chosenTools])].map(tool => <label key={tool} className="checkbox-field">
              <input type="checkbox" checked={chosenTools.includes(tool)} onChange={event => setRecord({...record,
                tools: event.target.checked ? [...chosenTools, tool] : chosenTools.filter(value => value !== tool)})}/>{tool}
            </label>)}
          </details>}
          {category === 'mcp' && <details className="advanced"><summary>发现工具 {discovered.length}</summary>{discovered.length
            ? discovered.map(tool => <p key={tool.name}>{tool.name}</p>) : '暂无工具'}</details>}
          <div className="modal-actions">
            {selected && <button type="button" className="secondary-button" onClick={() => setConfirmDelete(true)}>删除</button>}
            {category === 'mcp' && selected && <button type="button" className="secondary-button"
              disabled={record.endpoint !== entries[selected]?.endpoint}
              onClick={() => void change('test_mcp')}>测试已保存的连接</button>}
            <button type="button" className="secondary-button" onClick={() => select(selected)}>取消</button>
            <button type="submit" className="primary-button">保存</button>
          </div>
        </fieldset>
      </form>}
    </>}
    {confirmDelete && <ConfirmDialog message={`删除配置 ${selected}？`} cancel={() => setConfirmDelete(false)}
      confirm={() => {setConfirmDelete(false); void change('delete_extension');}}/>}
    <p className="muted" role="status">{busy ? '正在处理…' : feedback || (!catalog ? '正在加载扩展…' : '')}</p>
  </ManagementDialog>;
}

export function MemoryPanel({project, request, close}: PanelProps & {project: string}) {
  const [rows, setRows] = useState<Memory[]>([]);
  const [query, setQuery] = useState('');
  const [selected, setSelected] = useState<Memory['id'] | null>(null);
  const active = rows.find(row => row.id === selected);
  const readOnly = selected !== null && (!active || memoryReadOnly(active));
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [editing, setEditing] = useState(false);
  const [record, setRecord] = useState(blankMemory);
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState('');

  useEffect(() => {
    let current = true;
    setBusy(true);
    request<{memories: Memory[]}>({op: 'list_memory', project}).then(result => {
      if (current) setRows(result.memories);
    }).catch(error => {if (current) setFeedback(String(error.message ?? error));})
      .finally(() => {if (current) setBusy(false);});
    return () => { current = false; };
  }, [request, project]);

  function select(row?: Memory) {
    setEditing(false);
    setSelected(row?.id ?? null);
    setRecord(row ? {title: row.title, body: row.body, source: row.source,
      enabled: Boolean(row.enabled), pinned: Boolean(row.pinned)} : blankMemory);
    setFeedback('');
  }

  async function update(op: 'list_memory' | 'save_memory' | 'delete_memory', event?: FormEvent) {
    event?.preventDefault();
    if (op !== 'list_memory' && readOnly) return;
    setBusy(true);
    setFeedback('');
    try {
      const result = op === 'list_memory' ? null : await request<{id?: number}>({op, project, id: selected, record});
      const data = await request<{memories: Memory[]}>({op: 'list_memory', project, query});
      setRows(data.memories);
      select(data.memories.find(row => row.id === (op === 'delete_memory' ? null : result?.id ?? selected)));
      if (op === 'save_memory') setFeedback('已保存');
      if (op === 'delete_memory') setFeedback('已删除');
    } catch (error) {
      setFeedback(error instanceof Error ? error.message : String(error));
    } finally {
      setBusy(false);
    }
  }

  return <ManagementDialog title="项目记忆" close={close} busy={busy}>
    <p className="muted" title={project}>{project.split(/[\\/]/).filter(Boolean).at(-1) ?? project}</p>
    <SearchToggle label="搜索项目记忆" onClose={() => {setQuery('');
      void request<{memories: Memory[]}>({op: 'list_memory', project}).then(data => setRows(data.memories)).catch(error => setFeedback(String(error)));}}>
      <form className="connection-form" style={{display: 'flex', alignItems: 'center', gap: 7}}
      onSubmit={event => void update('list_memory', event)}>
      <input autoFocus type="search" value={query} aria-label="搜索项目记忆" placeholder="按关键词搜索"
        disabled={busy} onChange={event => setQuery(event.target.value)}/>
      <button className="secondary-button" type="submit" style={{flexShrink: 0}} disabled={busy}>搜索</button>
      </form>
    </SearchToggle>
    <div className="model-list memory-list">
      {rows.map(row => <button key={row.id} type="button" disabled={busy} onClick={() => select(row)}
        aria-pressed={row.id === selected} className={row.id === selected ? 'selected' : ''}>
        <span>{row.pinned ? '★ ' : ''}{row.title}{row.enabled ? '' : '（停用）'}</span>
        <small>{memoryReadOnly(row) ? '项目文件 · 只读' : 'SQLite'}</small>
      </button>)}
      <button type="button" disabled={busy} onClick={() => {select(); setEditing(true);}}><Plus size={14}/> 新建记忆</button>
    </div>
    {active && !editing && <div className="memory-detail">
      <div className="compact-panel-row">
        <strong>{active.title}</strong>
        {!readOnly && <button type="button" className="icon-button" title="编辑记忆" aria-label="编辑记忆"
          disabled={busy} onClick={() => setEditing(true)}><Pencil size={15}/></button>}
      </div>
      <small className="muted">{memoryLabel(active)} · {active.enabled ? '启用' : '停用'}{active.pinned ? ' · 固定' : ''}</small>
      <p className="compact-record-text">{active.body}</p>
    </div>}
    {editing && !readOnly && <form className="connection-form" onSubmit={event => void update('save_memory', event)}>
      <fieldset disabled={busy}>
        <label>标题<input value={record.title} onChange={event => setRecord({...record, title: event.target.value})}/></label>
        <label>正文<textarea required style={textAreaStyle} rows={5} value={record.body}
          onChange={event => setRecord({...record, body: event.target.value})}/></label>
        <label className="checkbox-field"><input type="checkbox" role="switch" checked={record.enabled}
          onChange={event => setRecord({...record, enabled: event.target.checked})}/>在 Agent 上下文中启用</label>
        <label className="checkbox-field"><input type="checkbox" role="switch" checked={record.pinned}
          onChange={event => setRecord({...record, pinned: event.target.checked})}/>固定到项目上下文</label>
        {selected !== null && <p className="muted">来源 · {record.source}</p>}
        <div className="modal-actions">
          {selected !== null && <button type="button" className="secondary-button" onClick={() => setConfirmDelete(true)}>删除</button>}
          <button type="button" className="secondary-button" onClick={() => select(rows.find(row => row.id === selected))}>取消</button>
          <button type="submit" className="primary-button">保存</button>
        </div>
      </fieldset>
    </form>}
    {confirmDelete && !readOnly && <ConfirmDialog message={`删除记忆「${record.title}」？`} cancel={() => setConfirmDelete(false)}
      confirm={() => {setConfirmDelete(false); void update('delete_memory');}}/>}
    <p className="muted" role="status">{busy ? '正在处理…' : feedback}</p>
  </ManagementDialog>;
}

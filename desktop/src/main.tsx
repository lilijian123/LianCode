import { useEffect, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { Channel, invoke } from '@tauri-apps/api/core';
import {
  AppWindow, ArrowUp, Boxes, Brain, CalendarClock, ChevronDown, ChevronRight, CircleAlert, Code2, FolderOpen, FolderPlus, GitCompareArrows,
  MessageCircle, Moon, PanelLeftClose, PanelLeftOpen, Pencil, Plus, Search, Settings, ShieldAlert, ShieldCheck, ShieldQuestion,
  Square, Sun, Terminal, Trash2, X,
} from 'lucide-react';
import type { MouseEvent as ReactMouseEvent } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { Inspector, ModelSettings } from './panels';
import { ProviderSettings } from './providers';
import { WorkspaceEditor } from './workspace-editor';
import { FREE_PROJECT, WorkspaceTree } from './workspace-tree';
import { ToolTranscript } from './activity';
import { toolActivitySummary } from './activity-data';
import { ExtensionsPanel, MemoryPanel } from './extensions';
import { ToolsPanel } from './tools';
import { ThemeProvider, useTheme } from './theme';
import type { Pane } from './panels';
import { buildConversation, commandHints, mergeSessionFrame } from './session';
import { conversationMetrics, conversationModel } from './conversation-metrics';
import type { CommandExtensions, Model, ProjectDetails, RollbackFile, SessionFrame, SessionView, Task, Workspace } from './session';
import './styles.css';

const errorLabels: Record<string, string> = {
  task_not_found: '找不到该对话',
  invalid_request: '请求数据无效，请检查输入',
  approval_not_pending: '这条审批已经结束',
  task_busy: '这条对话仍在执行',
  invalid_model: '模型配置无效，请检查地址、密钥和高级设置',
  model_not_found: '找不到已保存的模型连接',
  project_not_found: '找不到项目目录',
  model_secret_required: '修改 API 地址时，请重新输入密钥或清除已保存的密钥',
  keyring_error: '无法访问系统凭据库',
  provider_storage_error: '无法保存供应商配置，请检查配置目录权限',
  invalid_model_catalog: '供应商返回的模型列表格式无法读取',
  workspace_storage_error: '无法写入工作区配置',
  checkpoint_busy: '这个工作区正在执行任务，请在执行结束后回滚',
};

const permissionModes = {
  ask: {label: '请求批准', icon: ShieldQuestion, description: '需要批准的操作由你确认'},
  assist: {label: '帮我批准', icon: ShieldCheck, description: '自动批准工作区内符合规则的文件修改，其他操作仍可能询问'},
  full: {label: '完全访问权限', icon: ShieldAlert, description: '自动通过常规审批。明确禁止和项目权限规则继续生效'},
};
type PermissionMode = keyof typeof permissionModes;
type WorkspaceMenu = {x: number; y: number; project: string; task?: Task};
type WorkspaceAction = {kind: 'move' | 'delete' | 'delete-project'; project: string; task?: number; title: string};

async function request<T extends object = object>(operation: Record<string, unknown>) {
  const result = await invoke<({ok: true} & T) | {ok: false; error: string}>('desktop_request', {request: operation});
  if (!result.ok) throw new Error(errorLabels[result.error] ?? result.error);
  return result;
}

function baseName(path: string) {
  return path.replace(/[\\/]+$/, '').split(/[\\/]/).at(-1) || path;
}

function ApprovalPreview({description}: {description: string}) {
  const [title, target, ...details] = description.split(/\r?\n/);
  return <div className="approval-preview">
    <strong>{title}</strong>
    {target && <div className="approval-target"><FolderOpen size={14}/><span>{target}</span></div>}
    {details.length > 0 && <div className="approval-preview-lines" aria-label="操作预览">
      {details.map((line, index) => <div key={index} className={line.startsWith('+') ? 'addition'
        : line.startsWith('-') ? 'deletion' : undefined}>{line || '\u00a0'}</div>)}
    </div>}
  </div>;
}

function App() {
  const [permissionMode, setPermissionMode] = useState<PermissionMode>('ask');
  const PermissionIcon = permissionModes[permissionMode].icon;
  const [workspace, setWorkspace] = useState<Workspace | null>(null);
  const [project, setProject] = useState('');
  const [task, setTask] = useState<number | null>(null);
  const [draftModel, setDraftModel] = useState<string>();
  const [savingModel, setSavingModel] = useState(false);
  const [session, setSession] = useState<SessionView | null>(null);
  const [connected, setConnected] = useState(false);
  const [startup, setStartup] = useState(0);
  const [prompt, setPrompt] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [responding, setResponding] = useState(false);
  const [undo, setUndo] = useState<{task: number; run: number; files: RollbackFile[]; error?: string} | null>(null);
  const [pending, setPending] = useState<{task: number; id: string; prompt: string; previousTurns: number} | null>(null);
  const [requestError, setRequestError] = useState('');
  const [sidebar, setSidebar] = useState(true);
  const [pane, setPane] = useState<Pane | null>(null);
  const [transcript, setTranscript] = useState(false);
  const [settings, setSettings] = useState(false);
  const [legacySettings, setLegacySettings] = useState(false);
  const [commands, setCommands] = useState<CommandExtensions | null>(null);
  const [management, setManagement] = useState<'extensions' | 'memory' | 'catalog' | 'results' | 'automation' | null>(null);
  const [picker, setPicker] = useState(false);
  const [search, setSearch] = useState('');
  const [rename, setRename] = useState<{id: number; title: string} | null>(null);
  const [editor, setEditor] = useState<{initial: ProjectDetails; create: boolean} | null>(null);
  const [workspaceMenu, setWorkspaceMenu] = useState<WorkspaceMenu | null>(null);
  const [workspaceAction, setWorkspaceAction] = useState<WorkspaceAction | null>(null);
  const [moveTarget, setMoveTarget] = useState(FREE_PROJECT);
  const {nextTheme, nextLabel, setTheme} = useTheme();
  const composer = useRef<HTMLTextAreaElement>(null);
  const conversation = useRef<HTMLDivElement>(null);
  const stickToBottom = useRef(true);
  const watching = useRef(task);
  watching.current = task;

  function showError(error: unknown) {
    setRequestError(error instanceof Error ? error.message : String(error));
  }

  useEffect(() => {
    if (!connected || workspace) return;
    let cancelled = false;
    request<Workspace>({op: 'workspace'}).then(data => {
      if (cancelled) return;
      const current = data.current_project ?? data.projects[0] ?? FREE_PROJECT;
      setWorkspace(data);
      setProject(current);
      setTask(data.selected_conversations[current] ?? null);
    }).catch(error => {if (!cancelled) showError(error);});
    return () => {cancelled = true;};
  }, [connected, workspace, startup]);

  useEffect(() => {
    let view: SessionView | null = null;
    let streamId: string | undefined;
    let timer: number;
    let delay = 250;

    function closeStream() {
      window.clearTimeout(timer);
      if (streamId) void invoke('desktop_stop_stream', {streamId}).catch(() => {});
      streamId = undefined;
    }

    function connect() {
      closeStream();
      const id = crypto.randomUUID();
      streamId = id;
      const channel = new Channel<SessionFrame | {ok: true} | {ok: false; error: string}>();
      function reconnect() {
        if (streamId !== id) return;
        closeStream();
        setConnected(false);
        timer = window.setTimeout(connect, delay);
        delay = Math.min(delay * 2, 4000);
      }
      channel.onmessage = frame => {
        if (streamId !== id) return;
        if (!frame.ok) {
          closeStream();
          showError(errorLabels[frame.error] ?? frame.error);
          return;
        }
        if ('snapshot' in frame) {
          try {
            const next = mergeSessionFrame(view, frame);
            if (next !== view) {
              view = next;
              setSession(next);
              const finished = new Set(frame.events.filter(event => event.kind === 'transport_finished')
                .map(event => (event.data as {request_id: string}).request_id));
              setPending(previous => previous?.task === task && finished.has(previous.id) ? null : previous);
            }
          } catch {
            reconnect();
            return;
          }
        }
        delay = 250;
        setConnected(true);
      };
      void invoke('desktop_session_stream', {task, lastSeq: view?.snapshot.event_seq ?? 0,
        streamId: id, channel}).then(reconnect, reconnect);
    }

    function onVisibility() {
      if (document.visibilityState === 'visible') connect();
    }
    setSession(null);
    connect();
    document.addEventListener('visibilitychange', onVisibility);
    return () => {
      closeStream();
      document.removeEventListener('visibilitychange', onVisibility);
    };
  }, [task]);

  const currentSession = session?.snapshot.task.id === task ? session : null;
  const events = currentSession?.events ?? [];
  const latestRunEvent = events.findLast(event => event.kind === 'run_started');
  const latestRun = latestRunEvent?.data as {connection?: string} | undefined;
  const model = workspace ? conversationModel(workspace.models, workspace.current_model,
    task === null ? draftModel : workspace.conversation_models?.[task], latestRun?.connection) : '';
  const selectedModel = workspace?.models.find(item => item.name === model);
  const metrics = conversationMetrics(events, selectedModel);
  const active = Boolean(currentSession?.snapshot.active || pending?.task === task);
  const approval = currentSession?.snapshot.approval;
  const lastError = events.findLast(event => event.kind === 'transport_error');
  const outcome = events.findLast(event =>
    event.kind === 'transport_finished' || event.kind === 'state' || event.kind === 'sidecar_work_interrupted');
  const status = approval ? '等待审批' : active ? `运行中 · ${toolActivitySummary(events)}`
    : (outcome?.data as {status?: string} | undefined)?.status ?? '就绪';
  const currentTask = workspace?.tasks.find(item => item.id === task);
  const projectName = (path: string) => path === FREE_PROJECT ? '自由对话' : workspace?.project_details?.[path]?.name ?? baseName(path);
  const turns = currentSession ? buildConversation(currentSession.snapshot.messages, events, active,
    currentSession.snapshot.message_ids) : [];
  const retryableReply = status === '失败' && latestRunEvent && events.findLast(event => event.seq > latestRunEvent.seq &&
    (event.kind === 'model_incomplete' || event.kind === 'model_format_retry'));
  const pendingPrompt = pending?.task === task && turns.length <= pending.previousTurns ? pending.prompt : '';
  const empty = turns.length === 0 && !pendingPrompt;

  useEffect(() => {
    if (stickToBottom.current && conversation.current) {
      conversation.current.scrollTop = conversation.current.scrollHeight;
    }
  }, [session, task, pending]);

  useEffect(() => {
    function shortcut(event: KeyboardEvent) {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'b') {
        event.preventDefault();
        if (!event.repeat) setSidebar(value => !value);
        return;
      }
      if (event.key === 'Escape') {
        if (workspaceMenu) setWorkspaceMenu(null);
        else if (workspaceAction) setWorkspaceAction(null);
        else if (undo && !responding) setUndo(null);
        else if (editor) setEditor(null);
        else if (commands) setCommands(null);
        else if (management) setManagement(null);
        else if (settings && legacySettings) setLegacySettings(false);
        else if (settings) setSettings(false);
        else if (picker) setPicker(false);
        else if (rename !== null) setRename(null);
        else if (transcript) setTranscript(false);
        else setPane(null);
      }
      if (management || settings || rename !== null || editor || workspaceAction || undo) return;
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 't') {
        event.preventDefault();
        if (task !== null) setTranscript(value => !value);
      }
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault();
        setSearch('');
        setPicker(value => !value);
      }
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'n' && project && !submitting) {
        event.preventDefault();
        void select(project, null);
      }
    }
    document.addEventListener('keydown', shortcut);
    return () => document.removeEventListener('keydown', shortcut);
  }, [commands, management, picker, settings, legacySettings, rename, project, submitting, transcript, task,
    editor, workspaceAction, workspaceMenu, undo, responding]);

  async function select(nextProject: string, nextTask: number | null) {
    setRequestError('');
    setUndo(null);
    if (watching.current !== nextTask) {
      stickToBottom.current = true;
    }
    setDraftModel(undefined);
    setTask(nextTask);
    setProject(nextProject);
    setPicker(false);
    setWorkspaceMenu(null);
    setWorkspace(data => data && {...data, current_project: nextProject,
      selected_conversations: {...data.selected_conversations, [nextProject]: nextTask}});
    try {
      await request({op: 'select_workspace', project: nextProject, task: nextTask});
    } catch (error) {
      showError(error);
    }
  }

  function addProject() {
    setEditor({create: true, initial: {name: '', path: '', sources: []}});
  }

  async function saveProject(value: ProjectDetails) {
    if (editor?.create) {
      const {project: added} = await request<{project: string}>({op: 'create_project', path: value.path, name: value.name});
      const data = await request<Workspace>({op: 'workspace'});
      setWorkspace(data);
      await select(added, data.selected_conversations[added] ?? null);
    } else {
      await request({op: 'update_project', project: value.path, name: value.name, sources: value.sources});
      setWorkspace(await request<Workspace>({op: 'workspace'}));
    }
    setEditor(null);
  }

  function openWorkspaceMenu(event: ReactMouseEvent, path: string, item?: Task) {
    event.preventDefault();
    event.stopPropagation();
    const rect = event.currentTarget.getBoundingClientRect();
    setWorkspaceMenu({project: path, task: item,
      x: Math.min(event.clientX || rect.right, window.innerWidth - 192),
      y: Math.min(event.clientY || rect.bottom, window.innerHeight - 115)});
  }

  async function changeWorkspace() {
    if (!workspaceAction) return;
    setResponding(true);
    try {
      const {kind, project: path, task: target} = workspaceAction;
      if (kind === 'move') await request({op: 'move_task', project: moveTarget, task: target});
      else if (kind === 'delete') await request({op: 'delete_task', task: target});
      else await request({op: 'delete_project', project: path});
      const updated = await request<Workspace>({op: 'workspace'});
      setWorkspace(updated);
      if (kind === 'move' && target === task) await select(moveTarget, task);
      else if (kind === 'delete' && target === task) await select(project, null);
      else if (kind === 'delete-project' && path === project) await select(FREE_PROJECT, task);
      setWorkspaceAction(null);
    } catch (error) {
      showError(error);
    } finally {
      setResponding(false);
    }
  }

  async function send(input = prompt, direct?: {name: string; arguments: Record<string, unknown>}) {
    const text = input.trim();
    if (!connected || !text || !project || !model || active || submitting || savingModel) return false;
    setCommands(null);
    setRequestError('');
    setSubmitting(true);
    let destination = task;
    const id = crypto.randomUUID();
    try {
      if (destination === null) {
        const title = Array.from(text.split('\n')[0]).slice(0, 40).join('');
        const {task: created} = await request<{task: Task}>({op: 'new_task', project, title});
        destination = created.id;
        setWorkspace(data => data && {...data, tasks: [created, ...data.tasks],
          conversation_models: {...data.conversation_models, [created.id]: model},
          selected_conversations: {...data.selected_conversations, [project]: created.id}});
        setTask(destination);
      }
      stickToBottom.current = true;
      setPending({task: destination, id, prompt: text, previousTurns: turns.length});
      await request({op: 'submit', task: destination, prompt: text, model, permission_mode: permissionMode,
        ...(direct && {direct}), request_id: id});
      if (!direct) setPrompt(previous => previous.trim() === text ? '' : previous);
      if (direct) setManagement(null);
      return true;
    } catch (error) {
      setPending(previous => previous?.id === id ? null : previous);
      showError(error);
      return false;
    } finally {
      setSubmitting(false);
    }
  }

  async function command(operation: Record<string, unknown>) {
    setRequestError('');
    setResponding(true);
    try {
      await request({...operation, task});
    } catch (error) {
      showError(error);
    } finally {
      setResponding(false);
    }
  }

  async function previewRollback(run: number) {
    if (task === null) return;
    setRequestError('');
    setResponding(true);
    try {
      const {files} = await request<{files: RollbackFile[]}>({op: 'rollback_preview', task, run});
      if (watching.current === task) setUndo({task, run, files});
    } catch (error) {
      showError(error);
    } finally {
      setResponding(false);
    }
  }

  async function applyRollback() {
    if (!undo) return;
    setResponding(true);
    try {
      await request({op: 'rollback_apply', task: undo.task, run: undo.run});
      setUndo(null);
    } catch (error) {
      setUndo({...undo, error: error instanceof Error ? error.message : String(error)});
    } finally {
      setResponding(false);
    }
  }

  async function openCommands() {
    if (commands) {setCommands(null); return;}
    try {
      const data = await request<{extensions: CommandExtensions}>({op: 'list_extensions', project, task});
      setCommands(data.extensions);
    } catch (error) {
      showError(error);
    }
  }

  function modelArgs(config: Model, secret: string, clear: boolean) {
    return {config, ...(secret ? {secret} : {}), ...(clear ? {clear_secret: true} : {})};
  }

  async function saveModel(config: Model, secret: string, clear: boolean) {
    const {model: saved} = await request<{model: Model}>({op: 'save_model', ...modelArgs(config, secret, clear)});
    setWorkspace(data => data && {...data, current_model: saved.name,
      models: [...data.models.filter(value => value.name !== saved.name), saved]});
    if (task === null) setDraftModel(saved.name);
    setLegacySettings(false);
    composer.current?.focus();
  }

  async function refreshModels() {
    const data = await request<Workspace>({op: 'workspace'});
    setWorkspace(previous => previous && {...previous, models: data.models, current_model: data.current_model});
    if (task === null) setDraftModel(undefined);
  }

  async function changeModel(value: string) {
    if (task === null) {
      setDraftModel(value);
      return;
    }
    setSavingModel(true);
    try {
      await request({op: 'set_task_model', task, model: value});
      setWorkspace(previous => previous && {...previous,
        conversation_models: {...previous.conversation_models, [task]: value}});
    } catch (error) {
      showError(error);
    } finally {
      setSavingModel(false);
    }
  }

  async function renameTask(title: string) {
    if (!title.trim() || rename === null) return;
    try {
      const {task: updated} = await request<{task: Task}>({op: 'rename_task', task: rename.id, title: title.trim()});
      setWorkspace(data => data && {...data, tasks: data.tasks.map(item => item.id === updated.id ? updated : item)});
      setRename(null);
    } catch (error) {
      showError(error);
    }
  }

  return <div className={`app ${sidebar ? '' : 'sidebar-hidden'} ${pane ? 'inspector-visible' : ''}`}>
    {sidebar ? <aside className="sidebar" aria-label="项目与对话">
      <div className="brand">
        <span className="brand-icon"><Code2 size={19} strokeWidth={2.1}/></span><span>LianCode</span>
        <button className="icon-button" title="收起侧栏 (Ctrl+B)" aria-label="收起侧栏" aria-keyshortcuts="Control+B" onClick={() => setSidebar(false)}><PanelLeftClose size={17}/></button>
      </div>
      <button className="new-chat" disabled={!project || submitting} onClick={() => {void select(project, null); composer.current?.focus();}}>
        <Plus size={17}/> 新建对话 <kbd>Ctrl N</kbd>
      </button>
      <nav className="tree">
        <div className="tree-heading">
          <h2>项目</h2>
          <button className="icon-button" aria-label="搜索对话" title="搜索对话 (Ctrl+K)" onClick={() => {setSearch(''); setPicker(true);}}><Search size={15}/></button>
          <button className="icon-button" aria-label="添加项目" title="添加项目" disabled={!workspace || submitting} onClick={() => void addProject()}><FolderPlus size={16}/></button>
        </div>
        {workspace && <WorkspaceTree workspace={workspace} project={project} task={task} disabled={submitting}
          select={(path, id) => {void select(path, id); if (id === null) composer.current?.focus();}}
          projectMenu={openWorkspaceMenu} taskMenu={(event, item) => openWorkspaceMenu(event, item.project, item)}/>}
      </nav>
      <div className="sidebar-footer">
        <button className="settings-button" onClick={() => setSettings(true)} disabled={!workspace}><Settings size={16}/> 设置</button>
        <button className="icon-button" aria-label={`切换${nextLabel}主题`}
          title={`切换${nextLabel}主题`} onClick={() => setTheme(nextTheme)}>{nextTheme === 'dark' ? <Moon size={17}/> : <Sun size={17}/>}</button>
      </div>
      {workspace && <div className="management-links" aria-label="工作台管理">
        <button className="settings-button" onClick={() => setManagement('extensions')}><Boxes size={16}/> 扩展</button>
        <button className="settings-button" disabled={!project || project === FREE_PROJECT} onClick={() => setManagement('memory')}><Brain size={16}/> 记忆</button>
        <button className="settings-button" disabled={!project} onClick={() => setManagement('catalog')}><Terminal size={16}/> 工具</button>
        <button className="settings-button" disabled={!project} onClick={() => setManagement('automation')}><CalendarClock size={16}/> 自动化</button>
        <button className="settings-button" disabled={!task} onClick={() => setManagement('results')}><GitCompareArrows size={16}/> 工具结果</button>
      </div>}
    </aside> : <aside className="sidebar sidebar-rail" aria-label="侧栏快捷操作">
      <button className="icon-button" title="展开侧栏 (Ctrl+B)" aria-label="展开侧栏" aria-keyshortcuts="Control+B"
        onClick={() => setSidebar(true)}><PanelLeftOpen size={18}/></button>
      <button className="icon-button" title="项目" aria-label="项目" onClick={() => setSidebar(true)}><FolderOpen size={18}/></button>
      <button className="icon-button" title="对话" aria-label="对话" disabled={!workspace}
        onClick={() => {setSearch(''); setPicker(true);}}><MessageCircle size={18}/></button>
      <div className="rail-footer">
        <button className="icon-button" title="设置" aria-label="设置" disabled={!workspace}
          onClick={() => setSettings(true)}><Settings size={18}/></button>
        <button className="icon-button" title={`切换${nextLabel}主题`} aria-label={`切换${nextLabel}主题`}
          onClick={() => setTheme(nextTheme)}>{nextTheme === 'dark' ? <Moon size={18}/> : <Sun size={18}/>}</button>
      </div>
    </aside>}

    <main className="main">
      <header className="topbar">
        <div className="breadcrumbs">
          <FolderOpen size={16}/>
          <span title={project === FREE_PROJECT ? undefined : project}>{project ? projectName(project) : '工作台'}</span>
          {project && <><ChevronRight size={14}/><strong title={currentTask?.title}>{currentTask?.title ?? '新建对话'}</strong></>}
          {currentTask && <button className="icon-button rename-button" title="重命名对话" aria-label="重命名对话"
            onClick={() => setRename({id: currentTask.id, title: currentTask.title})}><Pencil size={13}/></button>}
        </div>
        <div className="topbar-actions">
          <button className="icon-button" title="打开新工作台窗口" aria-label="打开新工作台窗口"
            onClick={() => void invoke('open_workbench_window').catch(showError)}><AppWindow size={17}/></button>
          <button className={`details-button ${pane ? 'selected' : ''}`} aria-expanded={pane !== null}
            onClick={() => setPane(pane ? null : 'review')}><GitCompareArrows size={15}/> 详情</button>
        </div>
      </header>

      <div className={`conversation ${empty ? 'empty' : ''}`} ref={conversation} onScroll={event => {
        const element = event.currentTarget;
        stickToBottom.current = element.scrollHeight - element.scrollTop - element.clientHeight < 64;
      }}>
        {empty && <section className="welcome">
          <div className="welcome-mark"><Code2 size={36} strokeWidth={1.65}/></div>
          <h1>{project === FREE_PROJECT ? '开始自由对话' : project ? '在项目中开始对话' : '正在打开工作台'}</h1>
          <p>{project === FREE_PROJECT ? '直接输入消息，或从左侧选择项目。' : project
            ? '描述你的任务，或问一个关于当前代码的问题。'
            : '打开项目目录，在工作台中与 Harness 一起阅读、修改和验证代码。'}</p>
          {!project && workspace && <button className="primary-button" onClick={() => void addProject()}><FolderPlus size={16}/> 添加项目</button>}
          {project && !model && <button className="primary-button" onClick={() => setSettings(true)}><Settings size={16}/> 配置模型</button>}
        </section>}
        {!empty && <div className="turns">
          {turns.map((turn, index) => <section className="turn" key={index}>
            <div className="user-message"><span>你</span><div>{turn.prompt}</div></div>
            {(turn.answer || turn.checkpoint || (active && index === turns.length - 1 && !pendingPrompt)) &&
              <div className="assistant-message">
                <div className="assistant-label"><span><Code2 size={15}/></span> Harness
                  {turn.model && <small title={turn.model}>{turn.model}{turn.fallback ? ' · 备用模型' : ''}</small>}
                  {active && index === turns.length - 1 && !pendingPrompt && <i className="running-dot"/>}</div>
                {turn.answer && <div className="markdown">
                  <ReactMarkdown remarkPlugins={[remarkGfm]} skipHtml disallowedElements={['img']}
                    components={{a: ({children, href}) => <span className="markdown-link" title={href}>{children}</span>}}>{turn.answer}</ReactMarkdown>
                </div>}
                {turn.checkpoint !== undefined && <button type="button" className="secondary-button"
                  disabled={!connected || active || responding} onClick={() => void previewRollback(turn.checkpoint!)}>
                  回滚到此轮之前
                </button>}
              </div>}
          </section>)}
          {pendingPrompt && <section className="turn"><div className="user-message"><span>你</span><div>{pendingPrompt}</div></div>
            <div className="assistant-label"><span><Code2 size={15}/></span> Harness <i className="running-dot"/></div>
          </section>}
        </div>}
      </div>

      {transcript && task !== null && <section id="live-tool-panel" className="live-tool-panel" key={task} aria-label="实时工具详情">
        <header><strong><Terminal size={15}/> 实时工具详情</strong>
          <button className="secondary-button" onClick={() => setPane('activity')}>查看全部工具调用</button>
          <button className="icon-button" aria-label="关闭工具详情" onClick={() => setTranscript(false)}><X size={15}/></button>
        </header>
        <ToolTranscript events={events} live/>
      </section>}

      <div className="compose-area">
        <div className="compose-stack">
          {approval && connected && <section className="approval" aria-label="权限审批">
            <div className="approval-heading"><ShieldAlert size={18}/> 权限审批</div>
            <ApprovalPreview description={approval.description}/>
            <div className="approval-actions">
              <button className="secondary-button" disabled={responding} onClick={() => void command({op: 'approve', approval_id: approval.approval_id, allow: false})}>拒绝</button>
              {approval.can_reuse && <button className="secondary-button" disabled={responding}
                onClick={() => void command({op: 'approve', approval_id: approval.approval_id, allow: true, reuse: true})}>{approval.reuse_label ?? '本轮允许同一操作'}</button>}
              <button className="primary-button" disabled={responding}
                onClick={() => void command({op: 'approve', approval_id: approval.approval_id, allow: true})}>仅本次允许</button>
            </div>
          </section>}
          {!connected && <div className="alert" role="status"><CircleAlert size={17}/><span>正在重连本地服务…</span></div>}
          {connected && retryableReply && <div className="alert" role="status">
            <CircleAlert size={17}/><span>{retryableReply.kind === 'model_incomplete'
              ? '模型输出中断，已保留收到的内容。' : '模型没有给出有效的工具参数。'}</span>
            <button type="button" className="secondary-button" disabled={!model || submitting}
              onClick={() => void send('请根据原始用户请求与已保存的回复和工具回执继续上一轮。先确认已完成的操作，补齐剩余内容或重新提交有效的工具参数。')}>继续 / 重试</button>
          </div>}
          {connected && status === '已中断' && <div className="alert" role="status">
            <CircleAlert size={17}/><span>上次执行已中断。恢复后会先核对未确认的操作。</span>
            <button type="button" className="secondary-button" disabled={!model || submitting}
              onClick={() => void send('请从已保存的会话和任务状态继续上次中断的工作。先检查工具回执、工作区改动和团队状态，再决定后续操作。不要直接重复结果未知的操作。')}>恢复任务</button>
          </div>}
          {requestError && <div className="alert" role="alert"><CircleAlert size={17}/><span>{requestError}</span>
            {workspace
              ? <button className="icon-button" aria-label="关闭提示" onClick={() => setRequestError('')}><X size={16}/></button>
              : <button className="secondary-button" onClick={() => {setRequestError(''); setStartup(value => value + 1);}}>重试</button>}
          </div>}
          {lastError && lastError.seq > (events.findLast(event => event.kind === 'transport_submitted')?.seq ?? 0) &&
            <div className="alert" role="status"><CircleAlert size={17}/><span>{lastError.data as string}</span></div>}
          <form className="composer" onSubmit={event => {event.preventDefault(); void send();}}>
            {commands && <div className="command-list" aria-label="可用指令">
              {commandHints(commands, prompt.startsWith('/') ? prompt.split('\n')[0] : '').map(hint =>
                <button key={hint.input} type="button" onClick={() => {
                  setPrompt(hint.input); setCommands(null); composer.current?.focus();
                }}><code>{hint.input.trim()}</code><span>{hint.description}</span></button>)}
            </div>}
            <textarea aria-label="消息" placeholder={project ? '输入消息，或描述要完成的任务…' : '添加一个项目后即可开始'} rows={2} ref={composer}
              value={prompt} disabled={!project}
              onChange={event => setPrompt(event.target.value)}
              onKeyDown={event => {
                if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
                  event.preventDefault();
                  void send();
                }
              }}/>
            <div className="composer-toolbar">
              <button type="button" className="icon-button" aria-label="可用指令" title="可用指令"
                disabled={!project} aria-expanded={commands !== null} onClick={() => void openCommands()}><Terminal size={16}/></button>
              {workspace?.models.length ? <label className="model-select"><Code2 size={15}/>
                <select aria-label="当前对话使用的模型" title="选择下一轮使用的模型" value={model} disabled={submitting || active || savingModel}
                  onChange={event => void changeModel(event.target.value)}>
                  {workspace.models.map(item => <option key={item.name} value={item.name}>{item.name.startsWith('provider:')
                    ? `${item.model} · ${new URL(item.endpoint).hostname} · ${item.protocol === 'Anthropic Messages' ? 'Claude' : 'OpenAI'}`
                    : item.name}</option>)}
                </select><ChevronDown size={13}/></label>
                : <button className="model-select" type="button" disabled={!workspace} onClick={() => setSettings(true)}><Code2 size={15}/> 选择模型 <ChevronDown size={13}/></button>}
              <label className={`model-select permission-select permission-${permissionMode}`} title={permissionModes[permissionMode].description}>
                <PermissionIcon size={16}/>
                <select aria-label="此窗口的权限档位" value={permissionMode} disabled={submitting}
                  onChange={event => setPermissionMode(event.target.value as PermissionMode)}>
                  {(Object.keys(permissionModes) as PermissionMode[]).map(mode =>
                    <option key={mode} value={mode}>{permissionModes[mode].label}</option>)}
                </select><ChevronDown size={13}/>
              </label>
              <span className="key-hint">Shift + Enter 换行</span>
              {active ? <button type="button" className="send-button" disabled={!connected || responding} aria-label="停止执行"
                title="停止执行" onClick={() => void command({op: 'stop'})}><Square size={15} fill="currentColor"/></button>
                : <button className="send-button" disabled={!connected || !project || !model || !prompt.trim() || submitting || savingModel}
                  title="发送消息 (Enter)" aria-label="发送消息"><ArrowUp size={19}/></button>}
            </div>
          </form>
          {selectedModel && <div className="context-strip">
            <button type="button" className="context-meters" title="查看上下文和模型用量" onClick={() => setPane('usage')}>
              <span><span>上下文 <b>{metrics.input === null ? '—' : `${metrics.estimated ? '≈' : ''}${metrics.input.toLocaleString('zh-CN')}`}
                {' / '}{metrics.limit?.toLocaleString('zh-CN') ?? '—'}</b></span>
                <progress aria-label="上下文窗口占用" aria-valuetext={metrics.fill === null ? '未报告' : undefined}
                  max={100} value={metrics.fill ?? 0} data-unreported={metrics.fill === null}/></span>
              <span><span>缓存命中 <b>{metrics.cache === null ? '未报告' : `${metrics.cache.toFixed(1)}%`}</b></span>
                <progress aria-label="缓存命中率" aria-valuetext={metrics.cache === null ? '未报告' : undefined}
                  max={100} value={metrics.cache ?? 0} data-unreported={metrics.cache === null}/></span>
            </button>
          </div>}
          <footer className="compose-status"><span role="status"><i className={active ? 'live' : ''}/>{workspace ? status : requestError ? '连接失败' : '连接本地服务…'}</span>
            {task !== null && <button className="transcript-toggle" type="button" aria-expanded={transcript} aria-keyshortcuts="Control+T"
              title="实时工具详情 (Ctrl+T)" onClick={() => setTranscript(!transcript)}><Terminal size={13}/>{transcript ? '隐藏详情' : '显示详情'}</button>}
            {events.some(event => event.kind === 'tool_started' || event.kind === 'tool_finished') &&
              <button className="transcript-toggle" type="button" onClick={() => setPane('activity')}>查看全部工具调用</button>}
            {project && project !== FREE_PROJECT && <span className="compose-project" title={project}>{project}</span>}</footer>
        </div>
      </div>
    </main>

    {pane && <Inspector pane={pane} onPane={setPane} events={events} metrics={metrics} close={() => setPane(null)}/>}
    {management === 'extensions' && <ExtensionsPanel project={project || null} task={task} request={request} close={() => setManagement(null)}/>}
    {management === 'memory' && project && <MemoryPanel project={project} request={request} close={() => setManagement(null)}/>}
    {(management === 'catalog' || management === 'results' || management === 'automation') && project &&
      <ToolsPanel view={management} project={project} task={task} model={model} active={active || submitting} events={events}
        request={request} submit={send} close={() => setManagement(null)}/>}
    {settings && workspace && (!legacySettings ? <ProviderSettings request={request} running={active} fallbackModels={workspace.models}
      refresh={refreshModels} close={() => setSettings(false)} legacy={() => setLegacySettings(true)}/>
      : <ModelSettings models={workspace.models.filter(item => !item.name.startsWith('provider:'))} current={model} save={saveModel}
      fallbackModels={workspace.models}
      test={async (config, secret, clear) => (await request<{message: string}>({op: 'test_model', ...modelArgs(config, secret, clear)})).message}
      close={() => setLegacySettings(false)}/>)}
    {picker && workspace && <div className="modal-backdrop" onMouseDown={event => {if (event.currentTarget === event.target) setPicker(false);}}>
      <section className="modal session-picker" role="dialog" aria-modal="true" aria-labelledby="picker-title">
        <header className="modal-header"><h2 id="picker-title">切换对话</h2><button className="icon-button" aria-label="关闭对话列表" onClick={() => setPicker(false)}><X size={19}/></button></header>
        <label className="search-box"><Search size={17}/><input autoFocus aria-label="搜索对话名称" placeholder="搜索项目或对话名称" value={search} onChange={event => setSearch(event.target.value)}/></label>
        <div className="picker-results">
          {workspace.tasks.filter(item => `${item.title} ${projectName(item.project)}`.toLowerCase().includes(search.toLowerCase())).map(item =>
            <button key={item.id} onClick={() => void select(item.project, item.id)}><MessageCircle size={15}/><span>{item.title}</span><small>{projectName(item.project)}</small></button>)}
          {!workspace.tasks.length && <p className="muted">暂无对话。</p>}
        </div>
      </section>
    </div>}
    {rename !== null && <div className="modal-backdrop">
      <form className="modal rename-modal" role="dialog" aria-modal="true" aria-labelledby="rename-title"
        onSubmit={event => {event.preventDefault(); void renameTask(rename.title);}}>
        <header className="modal-header"><h2 id="rename-title">重命名对话</h2><button type="button" className="icon-button" aria-label="取消重命名" onClick={() => setRename(null)}><X size={19}/></button></header>
        <input autoFocus aria-label="对话名称" required value={rename.title} onChange={event => setRename({...rename, title: event.target.value})}/>
        <footer className="modal-actions"><button className="primary-button">保存</button></footer>
      </form>
    </div>}
    {editor && <WorkspaceEditor initial={editor.initial} create={editor.create} pick={() => invoke<string | null>('pick_project')}
      save={saveProject} close={() => setEditor(null)}/>}
    {workspaceMenu && <>
      <div className="workspace-context-dismiss" onMouseDown={() => setWorkspaceMenu(null)} onContextMenu={event => {
        event.preventDefault(); setWorkspaceMenu(null);
      }}/>
      <div className="workspace-context" style={{top: workspaceMenu.y, left: workspaceMenu.x}} aria-label="工作区操作">
        {workspaceMenu.task ? <>
          <button onClick={() => {setRename({id: workspaceMenu.task!.id, title: workspaceMenu.task!.title}); setWorkspaceMenu(null);}}><Pencil size={15}/> 重命名对话</button>
          <button onClick={() => {
            setMoveTarget(workspaceMenu.project === FREE_PROJECT ? workspace?.projects[0] ?? FREE_PROJECT : FREE_PROJECT);
            setWorkspaceAction({kind: 'move', project: workspaceMenu.project, task: workspaceMenu.task!.id, title: workspaceMenu.task!.title});
            setWorkspaceMenu(null);
          }}><FolderOpen size={15}/> 移动对话</button>
        </> : <>
          <button onClick={() => {
            const path = workspaceMenu.project;
            setEditor({create: false, initial: workspace?.project_details?.[path] ?? {path, name: baseName(path), sources: []}});
            setWorkspaceMenu(null);
          }}><FolderOpen size={15}/> 编辑项目源</button>
          <button onClick={() => {
            const path = workspaceMenu.project;
            setEditor({create: false, initial: workspace?.project_details?.[path] ?? {path, name: baseName(path), sources: []}});
            setWorkspaceMenu(null);
          }}><Pencil size={15}/> 重命名项目</button>
        </>}
        <button onClick={() => {
          setWorkspaceAction({kind: workspaceMenu.task ? 'delete' : 'delete-project', project: workspaceMenu.project,
            task: workspaceMenu.task?.id, title: workspaceMenu.task?.title ?? projectName(workspaceMenu.project)});
          setWorkspaceMenu(null);
        }}><Trash2 size={15}/> {workspaceMenu.task ? '删除对话' : '删除项目'}</button>
      </div>
    </>}
    {undo && <div className="modal-backdrop"><section className="modal" role="dialog" aria-modal="true" aria-labelledby="rollback-title">
      <header className="modal-header"><h2 id="rollback-title">回滚到此轮之前</h2>
        <button type="button" className="icon-button" aria-label="关闭回滚预览" disabled={responding}
          onClick={() => setUndo(null)}><X size={18}/></button></header>
      <p>还原以下文件在该轮开始前的内容。该轮新增的文件将移除。</p>
      <ul className="rollback-files">{undo.files.map(file => <li key={file.path}>
        <strong>{file.change}</strong> <code>{file.path}</code>{file.conflict && <span> · 该轮之后有变动</span>}
      </li>)}</ul>
      {undo.error && <p className="feedback" role="alert">{undo.error}</p>}
      <footer className="modal-actions">
        <button type="button" className="secondary-button" disabled={responding} onClick={() => setUndo(null)}>取消</button>
        <button type="button" className="primary-button" disabled={!connected || responding || undo.files.some(file => file.conflict)}
          onClick={() => void applyRollback()}>{responding ? '正在还原…' : '确认回滚'}</button>
      </footer>
    </section></div>}
    {workspaceAction && <div className="modal-backdrop"><form className="modal" role="dialog" aria-modal="true"
      aria-labelledby="workspace-action-title" onSubmit={event => {event.preventDefault(); void changeWorkspace();}}>
      <header className="modal-header"><h2 id="workspace-action-title">{workspaceAction.kind === 'move' ? '移动对话' : '确认删除'}</h2></header>
      <p>{workspaceAction.title}</p>
      {workspaceAction.kind === 'move' ? <label className="workspace-move">目标<select value={moveTarget} onChange={event => setMoveTarget(event.target.value)}>
        <option value={FREE_PROJECT}>自由对话</option>
        {workspace?.projects.map(path => <option key={path} value={path}>{projectName(path)}</option>)}
      </select></label> : <p className="muted">{workspaceAction.kind === 'delete-project' ? '项目下的对话将移到自由对话，本地文件保留。' : '对话将从列表移除，历史日志保留在本机。'}</p>}
      {requestError && <p className="feedback" role="alert">{requestError}</p>}
      <footer className="modal-actions"><button className="secondary-button" type="button" onClick={() => setWorkspaceAction(null)}>取消</button>
        <button className="primary-button" disabled={responding || (workspaceAction.kind === 'move' && moveTarget === workspaceAction.project)}>确认</button></footer>
    </form></div>}
  </div>;
}

createRoot(document.getElementById('root')!).render(<ThemeProvider><App/></ThemeProvider>);

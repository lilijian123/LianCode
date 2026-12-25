import { useEffect, useMemo, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { Channel, invoke } from '@tauri-apps/api/core';
import { listen } from '@tauri-apps/api/event';
import {
  AppWindow, ArrowDown, ArrowUp, Boxes, Brain, CalendarClock, ChevronDown, ChevronRight, CircleAlert, CirclePause, Code2, Coins, Database, FileText, FolderOpen, FolderPlus, FolderTree, GitCompareArrows,
  Layers, MessageCircle, Moon, MoreHorizontal, PanelLeftClose, PanelLeftOpen, Pencil, Plus, Search, Settings, ShieldAlert, ShieldCheck, ShieldQuestion,
  ListChecks, NotebookText, Presentation, Square, Sun, Terminal, Trash2, X,
} from 'lucide-react';
import type { MouseEvent as ReactMouseEvent } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { Inspector } from './panels';
import { ProviderSettings } from './providers';
import { Onboarding } from './onboarding';
import { SettingsPage } from './settings-page';
import type { SaveSetting, SettingsSection, SettingsValues } from './settings-page';
import { ModelMetadata } from './model-metadata';
import { ModelPicker } from './model-picker';
import { modelPickerGroups } from './model-picker-data';
import { ConfirmDialog, DropdownMenu, InfoPopover, MenuItems, Popover, SelectMenu } from './overlays';
import type { Anchor } from './overlay-data';
import { CommandPalette } from './command-palette';
import type { Command } from './command-palette';
import { FilePreviewDialog, OfficeArtifacts, ProjectFiles, roundChanges } from './project-files';
import type { FilePreview } from './project-files';
import { historyStep } from './workbench-shortcuts';
import { ApprovalCard } from './approval';
import { CodeBlock } from './code-block';
import { ContextGauge } from './context-gauge';
import { DoctorCard } from './doctor-card';
import { BackgroundWorkBar } from './background-work';
import type { DoctorReport } from './doctor-data';
import { codeReferences } from './conversation-content';
import { attachmentKind, attachmentLimit, mentionAt, mentionKey, officePreviewAttachment, replaceMention } from './composer-context';
import type { Attachment, Mention, Reference } from './composer-context';
import { WorkspaceEditor } from './workspace-editor';
import { FREE_PROJECT, WorkspaceTree } from './workspace-tree';
import { LiveToolPanel, TurnTools } from './activity';
import { fileWriteTools, toolActivitySummary } from './activity-data';
import { ExtensionsPanel, MemoryPanel } from './extensions';
import { ToolsPanel } from './tools';
import { ThemeProvider, useTheme } from './theme';
import { Titlebar } from './titlebar';
import type { Pane } from './panels';
import { buildConversation, commandHints, executionOutcome, mergeSessionFrame } from './session';
import { compactOutcome, conversationMetrics, conversationModel, sessionSpend, spendingAlerts } from './conversation-metrics';
import type { CommandExtensions, ProjectDetails, RollbackFile, SessionEvent, SessionFrame, SessionView, Task, Workspace } from './session';
import {conversationTitle, draftFromTask, starterChoices, taskTemplates} from './everyday-tasks';
import type {TaskTemplate} from './everyday-tasks';
import {draftKey, emptyDraft, reviseDraft, SelectionQueue, transferDraft} from './workspace-drafts';
import type {Draft, Drafts, Selection} from './workspace-drafts';
import './styles.css';
import { useConversationScroll } from './workbench-motion';
import { useWorkbenchToast, WorkbenchToasts } from './workbench-toast';
import './workbench-motion.css';

const starterIcons = {review: GitCompareArrows, test: ListChecks, guide: FolderTree, summary: NotebookText,
  word: FileText, slides: Presentation, plan: ListChecks, polish: Pencil, briefing: Layers};

const errorLabels: Record<string, string> = {
  background_work_inactive: '这个后台任务已结束或不在当前对话中',
  task_not_found: '找不到该对话',
  invalid_request: '请求数据无效，请检查输入',
  memory_sensitive: '记忆可能包含凭据，请移除敏感内容后再保存',
  memory_not_found: '记忆已不存在，请重新选择',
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
  checkpoint_busy: '任务正在执行，请结束后再管理快照',
  vision_required: '当前模型未启用视觉，不支持图片。请切换到支持图片的模型。',
};

const permissionModes = {
  ask: {label: '请求批准', icon: ShieldQuestion, description: '修改文件、运行命令和测试前由你确认'},
  assist: {label: '帮我批准', icon: ShieldCheck, description: '自动修改工作区内的常规文件，命令和测试仍需批准'},
  full: {label: '完全访问权限', icon: ShieldAlert, description: '自动修改文件，以当前账户运行命令、测试和临时脚本。项目规则优先'},
};
type PermissionMode = keyof typeof permissionModes;
type WorkspaceMenu = {point: Anchor; project: string; task?: Task};
type WorkspaceAction = {kind: 'move' | 'delete' | 'delete-project'; project: string; task?: number; title: string};
const noEvents: SessionEvent[] = [];
const startupIcon = new URL('../src-tauri/icons/icon.png', import.meta.url).href;
const managementItems = {extensions: '扩展', memory: '记忆', catalog: '工具', automation: '自动化', results: '工具结果'} as const;
type ManagementPage = keyof typeof managementItems;

type Startup = {phase: 'booting' | 'connecting' | 'loading_data' | 'ready'} | {phase: 'error'; message: string};
type ServiceLog = {op: string; code: string; time?: number; elapsed_ms?: number};

type ServiceError = {ok: false; error: string; code?: string; message?: string; retryable?: boolean};

class DesktopRequestError extends Error {
  constructor(readonly code: string, message: string, readonly retryable = false) {
    super(`${message}（${code}）`);
  }
}

function desktopError(result: ServiceError) {
  const code = result.code ?? result.error;
  return new DesktopRequestError(code, result.message ?? errorLabels[code] ?? result.error, result.retryable);
}

async function request<T extends object = object>(operation: Record<string, unknown>) {
  const forward = () => invoke<({ok: true} & T) | ServiceError>('desktop_request', {request: operation});
  let result;
  try {
    result = await forward();
    if (!result.ok && result.code === 'database_busy' && result.retryable &&
        ['workspace', 'settings_get', 'snapshot', 'provider_list'].includes(String(operation.op))) {
      await new Promise(resolve => window.setTimeout(resolve, 180));
      result = await forward();
    }
  } catch (error) {
    const reason = error instanceof Error ? error.message : String(error);
    throw new DesktopRequestError('desktop_ipc', reason);
  }
  if (!result.ok) throw desktopError(result);
  return result;
}

function baseName(path: string) {
  return path.replace(/[\\/]+$/, '').split(/[\\/]/).at(-1) || path;
}

function App() {
  const [permissionMode, setPermissionMode] = useState<PermissionMode>('ask');
  const PermissionIcon = permissionModes[permissionMode].icon;
  const [workspace, setWorkspace] = useState<Workspace | null>(null);
  const [project, setProject] = useState('');
  const [task, setTask] = useState<number | null>(null);
  const selection = useRef(new SelectionQueue());
  const [switching, setSwitching] = useState(false);
  const [retrySelection, setRetrySelection] = useState<Selection | null>(null);
  const [drafts, setDrafts] = useState<Drafts>(new Map());
  const owner = draftKey(project, task);
  const {prompt, attachments, model: draftModel, error: attachmentError, reading, template} = drafts.get(owner) ?? emptyDraft;

  function updateDraft(revise: (draft: Draft) => Draft, key = owner) {
    setDrafts(previous => reviseDraft(previous, key, revise));
  }

  function setPrompt(value: string | ((previous: string) => string)) {
    updateDraft(draft => {
      const prompt = typeof value === 'string' ? value : value(draft.prompt);
      return {...draft, prompt, template: prompt.trim() ? draft.template : undefined};
    });
  }

  function setAttachments(revise: (previous: Attachment[]) => Attachment[]) {
    updateDraft(draft => ({...draft, attachments: revise(draft.attachments)}));
  }

  function setAttachmentError(error: string) {
    updateDraft(draft => ({...draft, error}));
  }

  const [savingModel, setSavingModel] = useState(false);
  const [session, setSession] = useState<SessionView | null>(null);
  const [compactRequest, setCompactRequest] = useState<{task: number; id: string} | null>(null);
  const [doctorPending, setDoctorPending] = useState<{task: number | null; project: string} | null>(null);
  const [doctorReports, setDoctorReports] = useState<{task: number | null; project: string; report: DoctorReport}[]>([]);
  const [clearConfirm, setClearConfirm] = useState(false);
  const [connected, setConnected] = useState(false);
  const [startup, setStartup] = useState<Startup>({phase: 'booting'});
  const [startupAttempt, setStartupAttempt] = useState(0);
  const [startupLog, setStartupLog] = useState<ServiceLog[] | null>(null);
  const [mention, setMention] = useState<Mention | null>(null);
  const [contextItems, setContextItems] = useState<Reference[]>([]);
  const [contextIndex, setContextIndex] = useState(0);
  const [contextLoading, setContextLoading] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [responding, setResponding] = useState(false);
  const [undo, setUndo] = useState<{task: number; run: number; files: RollbackFile[]; error?: string} | null>(null);
  const [editMessage, setEditMessage] = useState<{id: number; prompt: string} | null>(null);
  const [openedFile, setOpenedFile] = useState<FilePreview | null>(null);
  const [pending, setPending] = useState<{task: number; id: string; prompt: string; previousTurns: number} | null>(null);
  const [requestError, setErrorMessage] = useState('');
  const [retryConnection, setRetryConnection] = useState(false);
  const [sidebar, setSidebar] = useState(true);
  const [pane, setPane] = useState<Pane | null>(null);
  const [transcript, setTranscript] = useState(false);
  const [settings, setSettings] = useState(false);
  const [settingsSection, setSettingsSection] = useState<SettingsSection>('general');
  const [preferences, setPreferences] = useState<SettingsValues | null>(null);
  const [settingsSaved, setSettingsSaved] = useState(false);
  const savedTimer = useRef(0);
  const settingsReturn = useRef<{scroll: number; stick: boolean; focus: HTMLElement | null} | null>(null);
  const [createProvider, setCreateProvider] = useState(false);
  const [commands, setCommands] = useState<CommandExtensions | null>(null);
  const [commandIndex, setCommandIndex] = useState(0);
  const commandTrigger = useRef<HTMLButtonElement>(null);
  const [management, setManagement] = useState<ManagementPage | null>(null);
  const [picker, setPicker] = useState(false);
  const [paletteSkills, setPaletteSkills] = useState<CommandExtensions>({});
  const [rename, setRename] = useState<{id: number; title: string} | null>(null);
  const [editor, setEditor] = useState<{initial: ProjectDetails; create: boolean; bind?: boolean} | null>(null);
  const [workspaceMenu, setWorkspaceMenu] = useState<WorkspaceMenu | null>(null);
  const [workspaceAction, setWorkspaceAction] = useState<WorkspaceAction | null>(null);
  const [moveTarget, setMoveTarget] = useState(FREE_PROJECT);
  const {nextTheme, nextLabel, setTheme} = useTheme();
  const composer = useRef<HTMLTextAreaElement>(null);
  const workspaceMenuAnchor = useRef<HTMLElement>(null);
  const history = useRef<NonNullable<ReturnType<typeof historyStep>>['cursor']>(null);
  const {notices, notify, dismiss} = useWorkbenchToast();
  const notifiedCompaction = useRef<string | null>(null);
  const watching = useRef(task);
  watching.current = task;
  const watchingProject = useRef(project);
  watchingProject.current = project;

  function setRequestError(message: string) {
    setErrorMessage(message);
    setRetrySelection(null);
    setRetryConnection(false);
  }

  function showError(error: unknown) {
    setRequestError(error instanceof Error ? error.message : String(error));
    setRetryConnection(error instanceof DesktopRequestError && (error.retryable || error.code === 'result_unknown'));
  }

  useEffect(() => {
    let waiting = true;
    const timeout = window.setTimeout(() => {
      waiting = false;
      setStartup(previous => previous.phase === 'ready' || previous.phase === 'error' ? previous : {
        phase: 'error', message: previous.phase === 'loading_data'
          ? '加载工作区超时（workspace_timeout）' : '本地服务尚未就绪（service_not_ready）',
      });
    }, 10_000);

    async function bootstrap() {
      setStartup({phase: 'connecting'});
      try {
        const readiness = await invoke<{ok: true} | ServiceError>('desktop_service_ready');
        if (!waiting) return;
        if (!readiness.ok) throw desktopError(readiness);
        setStartup({phase: 'loading_data'});
        const [data, result] = await Promise.all([
          request<Workspace>({op: 'workspace'}), request<{settings: SettingsValues}>({op: 'settings_get'}),
        ]);
        if (!waiting) return;
        setPreferences(result.settings);
        setPermissionMode(result.settings.window_permission as PermissionMode);
        const current = data.current_project ?? data.projects[0] ?? FREE_PROJECT;
        setProject(current);
        setTask(data.selected_conversations[current] ?? null);
        setWorkspace(data);
      } catch (error) {
        if (waiting) setStartup({phase: 'error', message: error instanceof Error ? error.message : String(error)});
      }
    }
    void bootstrap();
    return () => {waiting = false; window.clearTimeout(timeout);};
  }, [startupAttempt]);

  const workspaceLoaded = workspace !== null;
  useEffect(() => {
    if (!workspaceLoaded) return;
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
      const channel = new Channel<SessionFrame | {ok: true} | ServiceError>();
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
          const error = desktopError(frame);
          if (error.retryable) {
            reconnect();
            return;
          }
          closeStream();
          if (error.code === 'task_not_found' && task !== null) {
            setTask(null);
          } else {
            setStartup(previous => previous.phase === 'ready' ? previous : {phase: 'error', message: error.message});
            showError(error);
          }
          return;
        }
        if ('events' in frame) {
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
    window.addEventListener('liancode-reconnect', connect);
    return () => {
      closeStream();
      document.removeEventListener('visibilitychange', onVisibility);
      window.removeEventListener('liancode-reconnect', connect);
    };
  }, [task, workspaceLoaded]);

  const currentSession = session?.snapshot.task.id === task ? session : null;
  useEffect(() => {
    if (workspaceLoaded && (task === null || currentSession)) {
      setStartup(previous => previous.phase === 'loading_data' ? {phase: 'ready'} : previous);
    }
  }, [workspaceLoaded, task, currentSession]);

  const events = currentSession?.events ?? noEvents;
  const changes = useMemo(() => roundChanges(events), [events]);
  const fileRevision = events.findLast(event => event.kind === 'review' || event.kind === 'rollback_applied'
    || event.kind === 'tool_finished' && fileWriteTools.includes((event.data as {name: string}).name))?.seq ?? 0;
  const latestRunEvent = events.findLast(event => event.kind === 'run_started');
  const latestRun = latestRunEvent?.data as {connection?: string} | undefined;
  const modelGroups = useMemo(() => workspace ? modelPickerGroups(workspace) : [], [workspace]);
  const selectableModels = modelGroups.flatMap(group => group.models.map(item => ({...item, name: item.key})));
  const rememberedModel = draftModel ?? (task === null ? undefined : workspace?.conversation_models?.[task]);
  const aliases = workspace?.model_aliases;
  const model = workspace ? conversationModel(selectableModels, workspace.current_model,
    (rememberedModel && aliases?.[rememberedModel]) || rememberedModel,
    (latestRun?.connection && aliases?.[latestRun.connection]) || latestRun?.connection) : '';
  const selectedModel = workspace?.models.find(item => item.name === model);
  const metrics = conversationMetrics(events, selectedModel, aliases);
  const compactTracking = compactRequest?.task === task ? compactRequest : null;
  const compactResult = compactTracking && compactOutcome(events, compactTracking.id);
  const compaction = compactResult?.outcome ?? null;
  const savedTokens = compactResult?.savedTokens ?? 0;
  const compactBusy = Boolean(compactTracking && !compaction);
  useEffect(() => {
    if (compaction === 'saved' && compactTracking && notifiedCompaction.current !== compactTracking.id) {
      notifiedCompaction.current = compactTracking.id;
      notify(savedTokens ? `已压缩摘要 · 约节省 ${savedTokens.toLocaleString('zh-CN')} Token` : '已压缩摘要');
    }
  }, [compaction, compactTracking, notify, savedTokens]);
  const spend = sessionSpend(events);
  const compactSpend = spend.fees.size === 1 ? [...spend.fees].map(([currency, cost]) =>
    /^[A-Za-z]{3}$/.test(currency)
      ? new Intl.NumberFormat('zh-CN', {style: 'currency', currency, maximumFractionDigits: 8}).format(cost)
      : `${cost} ${currency}`).join('')
    + (spend.missing ? '*' : '') : spend.fees.size > 1 ? `${spend.fees.size} 币种` : '—';
  const lastRunStart = events.findLastIndex(event => event.kind === 'run_started' || event.kind === 'transport_submitted');
  const budgetAlerts = [
    ...spendingAlerts(spend, currentSession?.snapshot.budget).map(alert => `会话 · ${alert}`),
    ...(lastRunStart < 0 ? [] : spendingAlerts(sessionSpend(events.slice(lastRunStart + 1)),
      currentSession?.snapshot.run_budget).map(alert => `本次任务 · ${alert}`)),
  ];
  const modelReady = Boolean(workspace?.has_usable_model ?? workspace?.models.length);
  const projectReady = Boolean(workspace?.current_project || workspace?.projects.length);
  const setup = Boolean(workspace && (!modelReady || !projectReady));
  const recentInput = events.findLast(event => event.kind === 'transport_submitted')?.seq ?? 0;
  const searchDiagnostic = events.findLast(event => event.kind === 'search_diagnostic' && event.seq > recentInput)
    ?.data as {message?: string} | undefined;
  const active = Boolean(currentSession?.snapshot.active || pending?.task === task);
  const approval = currentSession?.snapshot.approval;
  const inputs = currentSession?.snapshot.inputs ?? [];
  const sentPrompts = [
    ...(currentSession?.snapshot.messages ?? []).filter(message => message.role === 'user' && message.origin !== 'internal')
      .map(message => message.content),
    ...inputs.map(input => input.prompt),
  ].filter((text): text is string => Boolean(text));
  const lastError = events.findLast(event => event.kind === 'transport_error');
  const outcome = executionOutcome(events);
  const status = approval ? '等待审批' : active ? `运行中 · ${toolActivitySummary(events)}` : outcome.status;
  const currentTask = workspace?.tasks.find(item => item.id === task);
  const projectName = (path: string) => path === FREE_PROJECT ? '自由对话' : workspace?.project_details?.[path]?.name ?? baseName(path);
  const projectDetails = project && project !== FREE_PROJECT ? workspace?.project_details?.[project] : undefined;
  const projectPath = project && project !== FREE_PROJECT ? projectDetails?.path ?? project : '';
  const sourceCount = projectDetails?.sources.length ?? 0;
  const turns = currentSession ? buildConversation(currentSession.snapshot.messages, events, active,
    currentSession.snapshot.message_ids) : [];
  const retryableReply = status === '失败' && latestRunEvent && events.findLast(event => event.seq > latestRunEvent.seq &&
    (event.kind === 'model_incomplete' || event.kind === 'model_format_retry'));
  const pendingPrompt = pending?.task === task && turns.length <= pending.previousTurns ? pending.prompt : '';
  const showDoctorPending = doctorPending?.task === task && doctorPending.project === project;
  const reports = new Map(doctorReports.filter(item => item.task === task && item.project === project)
    .map(item => [item.report.id, item.report]));
  for (const event of events) {
    if (event.kind === 'doctor_report') {
      const report = event.data as DoctorReport;
      reports.set(report.id, report);
    }
  }
  const doctorsByTurn = new Map<number, DoctorReport[]>();
  for (const report of reports.values()) {
    const index = turns.findLastIndex(turn => turn.userId !== undefined && turn.userId <= report.after_message_id);
    const group = doctorsByTurn.get(index) ?? [];
    group.push(report);
    doctorsByTurn.set(index, group);
  }
  const empty = turns.length === 0 && !pendingPrompt && !reports.size && !showDoctorPending;
  const {conversation, content, follow, detached, scroll, pause, restore, returnToTail} =
    useConversationScroll(task, project, startup.phase === 'ready', settings, empty);

  useEffect(() => {
    history.current = null;
  }, [task, project]);

  useEffect(() => {
    if (!picker || !project || !connected) return;
    let current = true;
    setPaletteSkills({});
    void request<{extensions: CommandExtensions}>({op: 'list_extensions', project, task})
      .then(result => {if (current) setPaletteSkills(result.extensions);})
      .catch(error => {if (current) showError(error);});
    return () => {current = false;};
  }, [picker, project, task, connected]);

  const contextQuery = mention?.query;
  useEffect(() => {
    setContextItems([]);
    setContextIndex(0);
    if (contextQuery === undefined || !project || !connected) {
      setContextLoading(false);
      return;
    }
    let cancelled = false;
    setContextLoading(true);
    const timer = window.setTimeout(() => {
      request<{items: Reference[]}>({op: 'context_search', project, task, query: contextQuery}).then(({items}) => {
        if (!cancelled) setContextItems(items);
      }).catch(error => {
        if (!cancelled) setAttachmentError(error instanceof Error ? error.message : String(error));
      }).finally(() => {
        if (!cancelled) setContextLoading(false);
      });
    }, contextQuery ? 130 : 0);
    return () => {cancelled = true; window.clearTimeout(timer);};
  }, [contextQuery, project, task, connected]);

  useEffect(() => {
    document.getElementById(`context-options-${contextIndex}`)?.scrollIntoView({block: 'nearest'});
  }, [contextIndex, contextItems]);

  useEffect(() => {
    function shortcut(event: KeyboardEvent) {
      if (event.defaultPrevented || event.isComposing) return;
      const dialog = management || settings || rename !== null || editor || workspaceAction || undo || editMessage || openedFile || clearConfirm;
      if ((event.ctrlKey || event.metaKey) && event.key === ',') {
        event.preventDefault();
        if (!event.repeat && workspace && (!dialog || settings && !management)) openSettings();
        return;
      }
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault();
        if (!event.repeat && workspace && !dialog) setPicker(value => !value);
        return;
      }
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'b') {
        event.preventDefault();
        if (!event.repeat && !dialog && !picker) setSidebar(value => !value);
        return;
      }
      if (event.key === 'Escape') {
        if (workspaceMenu) setWorkspaceMenu(null);
        else if (workspaceAction) setWorkspaceAction(null);
        else if (editMessage && !responding) setEditMessage(null);
        else if (openedFile) setOpenedFile(null);
        else if (undo && !responding) setUndo(null);
        else if (editor) setEditor(null);
        else if (commands) setCommands(null);
        else if (management) setManagement(null);
        else if (settings) closeSettings();
        else if (picker) setPicker(false);
        else if (rename !== null) setRename(null);
        else if (active && task !== null && connected && !responding && !event.repeat) {
          event.preventDefault();
          void command({op: 'stop'});
        }
        else if (transcript) setTranscript(false);
        else setPane(null);
        return;
      }
      if (dialog || picker) return;
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 't') {
        event.preventDefault();
        if (task !== null) setTranscript(value => !value);
      }
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'n' && project && !submitting && !responding && !savingModel) {
        event.preventDefault();
        void select(project, null);
      }
    }
    document.addEventListener('keydown', shortcut);
    return () => document.removeEventListener('keydown', shortcut);
  }, [commands, management, picker, settings, rename, project, submitting, transcript, task,
    editor, workspaceAction, workspaceMenu, undo, responding, editMessage, openedFile, workspace, active, connected, clearConfirm, savingModel]);

  async function select(nextProject: string, nextTask: number | null, action?: Selection['action']) {
    if (submitting || savingModel || (action && (selection.current.busy || reading))) return;
    setPicker(false);
    setWorkspaceMenu(null);
    setRequestError('');
    setSwitching(true);
    const result = await selection.current.submit({project: nextProject, task: nextTask, action}, async target => {
      try {
        await request({op: 'select_workspace', project: target.project, task: target.task});
      } catch (error) {
        // A dropped acknowledgement is not proof of a failed write. Check before offering a retry.
        if (error instanceof DesktopRequestError && ['result_unknown', 'desktop_ipc'].includes(error.code)) {
          const current = await request<Workspace>({op: 'workspace'});
          if (current.current_project === target.project &&
              current.selected_conversations[target.project] === target.task) return;
        }
        throw error;
      }
    });
    if (!result) return; // An earlier call drains the queue and applies the confirmed selection.
    setSwitching(false);
    const confirmed = result.saved.at(-1);
    if (confirmed) {
      setWorkspace(data => {
        if (!data) return data;
        const selected = {...data.selected_conversations};
        for (const saved of result.saved) selected[saved.project] = saved.task;
        return {...data, current_project: confirmed.project, selected_conversations: selected};
      });
      if (confirmed.action === 'bind') {
        const target = draftKey(confirmed.project, null);
        const {reason} = transferDraft(drafts, owner, target, 'bind');
        setDrafts(previous => transferDraft(previous, owner, target, 'bind', model).drafts);
        if (reason === 'moved') notify('已把草稿移到项目新对话');
        if (reason === 'occupied') notify('项目已有草稿，原草稿仍在自由对话');
        if (reason === 'scoped') notify('原草稿含会话引用，已保留在自由对话');
      } else if (confirmed.action === 'clear') {
        setDoctorReports(previous => previous.filter(item => item.task !== null || item.project !== project));
        updateDraft(draft => draft.prompt.trim() === '/clear' ? emptyDraft : draft);
      }
      setUndo(null);
      setEditMessage(null);
      setOpenedFile(null);
      setMention(null);
      setCommands(null);
      history.current = null;
      setTask(confirmed.task);
      setProject(confirmed.project);
      if (confirmed.task === null) requestAnimationFrame(() => composer.current?.focus({preventScroll: true}));
    }
    if (result.failed) {
      showError(result.failed.error);
      setRetrySelection(result.failed.target);
    }
  }

  useEffect(() => {
    if (startup.phase !== 'ready') return;
    let mounted = true;
    async function openNotification() {
      try {
        const target = await invoke<number | null>('take_notification_target');
        if (target === null || !mounted) return;
        const current = await request<Workspace>({op: 'workspace'});
        if (!mounted) return;
        const destination = current.tasks.find(item => item.id === target);
        if (!destination) return;
        setWorkspace(current);
        setSettings(false);
        await select(destination.project, target);
      } catch (error) {
        if (mounted) showError(error);
      }
    }
    const listener = listen('desktop-notification-open', () => void openNotification());
    void listener.then(() => {if (mounted) void openNotification();}).catch(showError);
    return () => {
      mounted = false;
      void listener.then(unlisten => unlisten(), () => {});
    };
  }, [startup.phase]);

  function clearConversation() {
    setClearConfirm(false);
    void select(project, null, 'clear');
  }

  async function runDoctor() {
    if (doctorPending) return false;
    const scope = {task, project};
    setDoctorPending(scope);
    setRequestError('');
    setPrompt(previous => previous.trim() === '/doctor' ? '' : previous);
    try {
      const {report, persisted} = await request<{report: DoctorReport; persisted: boolean}>({op: 'doctor', task});
      if (!persisted) setDoctorReports(previous => [...previous.slice(-9), {...scope, report}]);
      if (watching.current === task && watchingProject.current === project) returnToTail();
      return true;
    } catch (error) {
      if (watching.current === task && watchingProject.current === project) showError(error);
      return false;
    } finally {
      setDoctorPending(null);
    }
  }

  function addProject() {
    setEditor({create: true, initial: {name: '', path: '', sources: []}});
  }

  const projectChoices = project === FREE_PROJECT ? [
    ...(workspace?.projects ?? []).map(path => ({
      value: path, label: projectName(path), icon: <FolderOpen size={15}/>,
      run: () => void select(path, null, 'bind'),
    })),
    {value: '', label: '添加项目', icon: <FolderPlus size={15}/>,
      run: () => setEditor({create: true, bind: true, initial: {name: '', path: '', sources: []}})},
  ] : [];

  async function initializeWorkspace(free: boolean) {
    if (free) {
      await request({op: 'select_workspace', project: FREE_PROJECT, task: null});
      setProject(FREE_PROJECT);
    } else {
      const path = await invoke<string | null>('pick_project');
      if (!path) return;
      const {project: added} = await request<{project: string}>({op: 'add_project', path});
      setProject(added);
    }
    const data = await request<Workspace>({op: 'workspace'});
    setWorkspace(data);
    setTask(data.current_project ? data.selected_conversations[data.current_project] ?? null : null);
    window.requestAnimationFrame(() => composer.current?.focus());
  }

  function openSettings(section: SettingsSection = 'general') {
    if (!settings) settingsReturn.current = {
      scroll: conversation.current?.scrollTop ?? 0,
      stick: follow.current,
      focus: document.activeElement instanceof HTMLElement && !picker ? document.activeElement : composer.current,
    };
    setCommands(null);
    setMention(null);
    setWorkspaceMenu(null);
    setPicker(false);
    setSettingsSection(section);
    setSettings(true);
  }

  function closeSettings() {
    const previous = settingsReturn.current;
    setSettings(false);
    requestAnimationFrame(() => {
      if (!previous) return;
      restore(previous.scroll, previous.stick);
      if (previous.focus?.isConnected) previous.focus.focus({preventScroll: true});
      else composer.current?.focus({preventScroll: true});
    });
  }

  function indicateSaved() {
    setSettingsSaved(true);
    window.clearTimeout(savedTimer.current);
    savedTimer.current = window.setTimeout(() => setSettingsSaved(false), 2200);
  }

  const saveSetting: SaveSetting = async (key, value) => {
    await request({op: 'settings_save', key, value});
    setPreferences(previous => previous && {...previous, [key]: value});
    indicateSaved();
  };

  useEffect(() => {
    document.documentElement.style.setProperty('--code-size', `${preferences?.code_size ?? 12}px`);
  }, [preferences?.code_size]);

  function openPreferences(page: 'search' | 'budget') {
    openSettings(page === 'search' ? 'context' : 'automation');
  }

  function openDoctorSettings(target: 'search' | 'catalog') {
    if (target === 'catalog') setManagement('catalog');
    else openPreferences('search');
  }

  async function saveProject(value: ProjectDetails) {
    if (editor?.create) {
      const {project: added} = await request<{project: string}>({op: 'create_project', path: value.path, name: value.name, select: false});
      const data = await request<Workspace>({op: 'workspace'});
      setWorkspace(data);
      await select(added, editor.bind ? null : data.selected_conversations[added] ?? null, editor.bind ? 'bind' : undefined);
    } else {
      await request({op: 'update_project', project: value.path, name: value.name, sources: value.sources});
      setWorkspace(await request<Workspace>({op: 'workspace'}));
    }
    setEditor(null);
  }

  function openWorkspaceMenu(event: ReactMouseEvent, path: string, item?: Task) {
    event.preventDefault();
    event.stopPropagation();
    if (selection.current.busy || submitting || savingModel || responding) return;
    const rect = event.currentTarget.getBoundingClientRect();
    workspaceMenuAnchor.current = event.currentTarget instanceof HTMLButtonElement ? event.currentTarget
      : event.currentTarget.querySelector('button');
    const x = event.clientX || rect.right;
    const y = event.clientY || rect.bottom;
    setWorkspaceMenu({project: path, task: item, point: {left: x, right: x, top: y, bottom: y}});
  }

  async function changeWorkspace() {
    if (!workspaceAction) return;
    setResponding(true);
    try {
      const {kind, project: path, task: target} = workspaceAction;
      const affected = workspace?.tasks.filter(item => kind === 'delete-project' ? item.project === path : item.id === target) ?? [];
      if (affected.some(item => drafts.get(draftKey(path, item.id))?.reading) ||
          (kind === 'delete-project' && drafts.get(draftKey(path, null))?.reading)) {
        throw new Error('附件正在读取，请稍后重试');
      }
      if (kind === 'move') await request({op: 'move_task', project: moveTarget, task: target});
      else if (kind === 'delete') await request({op: 'delete_task', task: target});
      else await request({op: 'delete_project', project: path});
      setDrafts(previous => {
        let next = previous;
        for (const item of affected) {
          const from = draftKey(path, item.id);
          if (!next.has(from)) continue;
          if (kind === 'delete') next = reviseDraft(next, from, () => emptyDraft);
          else next = transferDraft(next, from, draftKey(kind === 'move' ? moveTarget : FREE_PROJECT, item.id), 'move').drafts;
        }
        return kind === 'delete-project' ? reviseDraft(next, draftKey(path, null), () => emptyDraft) : next;
      });
      const updated = await request<Workspace>({op: 'workspace'});
      setWorkspace(updated);
      if (target === task || (kind === 'delete-project' && path === project)) {
        // The previous owner no longer exists. Use the service fallback even if reselecting fails.
        const fallback = updated.current_project ?? FREE_PROJECT;
        setProject(fallback);
        setTask(updated.selected_conversations[fallback] ?? null);
        setCommands(null);
        setMention(null);
        if (kind === 'move') await select(moveTarget, task);
        else if (kind === 'delete-project' && task !== null) await select(FREE_PROJECT, task);
      }
      setWorkspaceAction(null);
    } catch (error) {
      showError(error);
    } finally {
      setResponding(false);
    }
  }

  function insertReference(attachment: Reference) {
    if (!mention) return;
    if (attachments.length >= attachmentLimit && !attachments.some(item => item.kind === attachment.kind && item.name === attachment.name)) {
      setAttachmentError('每条消息最多附加 8 项上下文。');
      return;
    }
    const insertion = replaceMention(prompt, mention, attachment);
    setAttachments(previous => previous.some(item => item.kind === attachment.kind && item.name === attachment.name)
      ? previous : [...previous, insertion.attachment]);
    setPrompt(insertion.prompt);
    setMention(null);
    setAttachmentError('');
    window.requestAnimationFrame(() => {
      composer.current?.focus();
      composer.current?.setSelectionRange(insertion.caret, insertion.caret);
    });
  }

  async function attachFiles(files: File[]) {
    if (reading || submitting || selection.current.busy) return;
    updateDraft(draft => ({...draft, reading: true, error: ''}));
    const added: Attachment[] = [];
    for (const file of files) {
      if (attachments.length + added.length >= attachmentLimit) {
        setAttachmentError('每条消息最多附加 8 项上下文。');
        break;
      }
      const check = attachmentKind(file, selectedModel?.vision ?? false);
      if (check.error) {
        setAttachmentError(check.error);
        continue;
      }
      try {
        const data = check.kind === 'image' ? await new Promise<string>((resolve, reject) => {
          const reader = new FileReader();
          reader.onload = () => resolve(String(reader.result));
          reader.onerror = reject;
          reader.readAsDataURL(file);
        }) : new TextDecoder('utf-8', {fatal: true}).decode(await file.arrayBuffer());
        if (check.kind === 'text' && data.includes('\0')) throw new Error();
        added.push({kind: check.kind!, name: file.name, data});
      } catch {
        setAttachmentError(`无法读取 ${file.name}。请使用 UTF-8 文本文件或支持的图片。`);
      }
    }
    // The file reader may finish after navigation. Its closure still owns the original key.
    updateDraft(draft => ({...draft, reading: false,
      attachments: [...draft.attachments, ...added].slice(0, attachmentLimit)}));
    if (added.length && watching.current === task && watchingProject.current === project) setMention(null);
  }

  async function send(input = prompt, direct?: {name: string; arguments: Record<string, unknown>},
                      includeAttachments = false, activeMode = 'queue', compact = false) {
    if (selection.current.busy || switching || reading || (task !== null && !currentSession)) return false;
    const commandText = !direct ? input.trim() : '';
    if (connected && (commandText === '/doctor' || commandText === '/clear')) {
      setCommands(null);
      setMention(null);
      if (commandText === '/doctor') return runDoctor();
      if (!project || active || submitting || responding || showDoctorPending) {
        setRequestError(!project ? '请先打开项目或自由对话' : '请等待当前操作结束后再开启新对话');
        return false;
      }
      if (attachments.length) setClearConfirm(true);
      else clearConversation();
      return true;
    }
    const compactionRequest = commandText === '/compact';
    const included = includeAttachments && !compactionRequest ? attachments : [];
    const text = input.trim() || (included.length ? '请查看本轮附加的上下文。' : '');
    if (compactionRequest && (active || task === null)) {
      setRequestError(active ? '请等待当前任务结束后再压缩摘要' : '请先选择要压缩的对话');
      return false;
    }
    if (!connected || !text || !project || !model || submitting || savingModel || (!active && setup)) return false;
    if (active && (direct || included.length)) {
      setAttachmentError('运行中的补充指令支持文本。附件可在下一次手动发送时使用。');
      return false;
    }
    if (included.some(item => item.kind === 'image') && !selectedModel?.vision) {
      setAttachmentError(errorLabels.vision_required);
      return false;
    }
    setCommands(null);
    setMention(null);
    setRequestError('');
    setSubmitting(true);
    let destination = task;
    let sentOwner = owner;
    const id = crypto.randomUUID();
    try {
      if (active && destination !== null) {
        await request({op: activeMode, task: destination, prompt: text, permission_mode: permissionMode});
        if (watching.current === destination) returnToTail();
        history.current = null;
        setPrompt(previous => previous.trim() === text ? '' : previous);
        return true;
      }
      if (destination === null) {
        const title = conversationTitle(text, includeAttachments ? template : undefined, preferences?.auto_title);
        const {task: created} = await request<{task: Task}>({op: 'new_task', project, title});
        destination = created.id;
        sentOwner = draftKey(created.project, created.id);
        const to = sentOwner;
        if (includeAttachments) setDrafts(previous => transferDraft(previous, owner, to, 'create').drafts);
        setWorkspace(data => data && {...data, tasks: [created, ...data.tasks],
          conversation_models: {...data.conversation_models, [created.id]: model},
          selected_conversations: {...data.selected_conversations, [project]: created.id}});
        setTask(destination);
      }
      if (compactionRequest) setCompactRequest({task: destination, id});
      setPending({task: destination, id, prompt: text, previousTurns: turns.length});
      await request({op: 'submit', task: destination, prompt: text, model, permission_mode: permissionMode,
        ...(direct && {direct}), ...(included.length > 0 && {attachments: included}), request_id: id});
      if (watching.current === destination) returnToTail();
      if (!direct && !compact && includeAttachments) {
        history.current = null;
        updateDraft(draft => ({
          ...draft,
          prompt: draft.prompt.trim() === text ? '' : draft.prompt,
          template: draft.prompt.trim() === text ? undefined : draft.template,
          attachments: draft.attachments.filter(item => !included.includes(item)),
          error: '',
        }), sentOwner);
      }
      if (direct) setManagement(null);
      return true;
    } catch (error) {
      setPending(previous => previous?.id === id ? null : previous);
      if (compactionRequest) setCompactRequest(previous => previous?.id === id ? null : previous);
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

  async function branch(messageId: number, mode: 'fork' | 'regenerate' | 'edit', text?: string) {
    if (task === null || selection.current.busy) return;
    setRequestError('');
    setResponding(true);
    try {
      const result = await request<{task: Task; prompt: string | null}>({
        op: 'branch', task, message_id: messageId, mode, ...(text !== undefined && {prompt: text}),
      });
      const created = result.task;
      setWorkspace(data => data && {...data, tasks: [created, ...data.tasks],
        conversation_models: {...data.conversation_models, [created.id]: model},
        selected_conversations: {...data.selected_conversations, [created.project]: created.id}});
      setProject(created.project);
      setTask(created.id);
      setEditMessage(null);
      setMention(null);
      setCommands(null);
      if (result.prompt) {
        const id = crypto.randomUUID();
        setPending({task: created.id, id, prompt: result.prompt, previousTurns: -1});
        try {
          await request({op: 'submit', task: created.id, model, prompt: result.prompt, request_id: id,
            permission_mode: permissionMode});
        } catch (error) {
          setPending(previous => previous?.id === id ? null : previous);
          const prompt = result.prompt;
          updateDraft(draft => ({...draft, prompt}), draftKey(created.project, created.id));
          throw error;
        }
      }
    } catch (error) {
      showError(error);
    } finally {
      setResponding(false);
    }
  }

  async function openProjectFile(path: string) {
    if (!project || project === FREE_PROJECT && task === null) return;
    try {
      const file = await request<FilePreview>(project === FREE_PROJECT && !/\.(docx|pptx)$/i.test(path)
        ? {op: 'read_project_file', task, path} : {op: 'project_file', project, task, path});
      if (watchingProject.current === project && watching.current === task) setOpenedFile(file);
    } catch (error) {
      if (watchingProject.current !== project || watching.current !== task) return;
      const removed = changes.get(path);
      if (removed?.status === 'deleted' && removed.lines.some(line => line.kind === 'deletion')) {
        const content = removed.lines.filter(line => line.kind === 'deletion').map(line => line.text).join('\n');
        setOpenedFile({path, content, deleted: true, truncated: false, changed: [[1, removed.deletions]]});
      } else showError(error);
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
      notify('已回滚文件');
    } catch (error) {
      setUndo({...undo, error: error instanceof Error ? error.message : String(error)});
    } finally {
      setResponding(false);
    }
  }

  const slashInput = /^\/[^\n]*$/.test(prompt);
  const localInput = prompt.trim() === '/doctor' || prompt.trim() === '/clear';
  useEffect(() => {
    if (!slashInput || !connected) return;
    let current = true;
    setCommandIndex(0);
    setCommands({});
    if (!project) return;
    request<{extensions: CommandExtensions}>({op: 'list_extensions', project, task})
      .then(data => {if (current) setCommands(previous => previous ? data.extensions : previous);})
      .catch(() => {});
    return () => {current = false;};
  }, [slashInput, project, task, connected]);

  async function openCommands() {
    if (commands) {setCommands(null); return;}
    setCommandIndex(0);
    setCommands({});
    if (!project || !connected) return;
    try {
      const data = await request<{extensions: CommandExtensions}>({op: 'list_extensions', project, task});
      setCommands(previous => previous ? data.extensions : previous);
    } catch { /* Built-ins remain available if extension listing fails. */ }
  }

  async function refreshModels() {
    const data = await request<Workspace>({op: 'workspace'});
    setWorkspace(previous => previous && {...previous, models: data.models, model_catalog: data.model_catalog, current_model: data.current_model,
      has_usable_model: data.has_usable_model, model_aliases: data.model_aliases});
  }

  async function changeModel(value: string) {
    if (value === model || selection.current.busy) return;
    if (task === null) {
      updateDraft(draft => ({...draft, model: value}));
      notify('模型已切换');
      return;
    }
    setSavingModel(true);
    try {
      await request({op: 'set_task_model', task, model: value});
      setWorkspace(previous => previous && {...previous,
        conversation_models: {...previous.conversation_models, [task]: value}});
      updateDraft(draft => ({...draft, model: value}));
      notify('模型已切换');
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

  const scope = project === FREE_PROJECT ? 'free' : 'project';
  const taskStarters = project ? taskTemplates[scope] : [];
  const {primary, more} = starterChoices(scope);
  const hasDraft = Boolean(prompt.trim() || attachments.length);

  function insertTaskDraft(item: TaskTemplate) {
    updateDraft(draft => ({...draft, prompt: draftFromTask(draft.prompt, item.prompt),
      template: draft.prompt.trim() ? draft.template : item}));
    setCommands(null);
    setMention(null);
    history.current = null;
    window.requestAnimationFrame(() => {
      const input = composer.current;
      input?.focus();
      if (input) input.setSelectionRange(input.value.length, input.value.length);
    });
  }

  const sections = (Object.entries(managementItems) as [ManagementPage, string][]).filter(([id]) =>
    id === 'extensions' || (id === 'memory' ? project && project !== FREE_PROJECT : id === 'results' ? task !== null : project));
  const managementIcons = {extensions: Boxes, memory: Brain, catalog: Terminal, automation: CalendarClock, results: GitCompareArrows};
  const managementMenu = <DropdownMenu label="工作台管理" trigger={<Boxes size={17}/>} side="up"
    items={sections.map(([value, label]) => {
      const Icon = managementIcons[value];
      return {value, label, icon: <Icon size={15}/>, run: () => setManagement(value)};
    })}/>;
  const hints = commands ? commandHints(commands, prompt.startsWith('/') ? prompt.split('\n')[0] : '') : [];
  const hintIndex = Math.min(commandIndex, hints.length - 1);
  const palette: Command[] = picker && workspace ? [
    ...(project && !submitting ? [{id: 'new', label: '新建对话', detail: 'Ctrl/Cmd + N',
      run: () => void select(project, null)}] : []),
    {id: 'settings', label: '打开设置', run: () => openSettings()},
    {id: 'sidebar', label: '切换侧栏', detail: 'Ctrl/Cmd + B', run: () => setSidebar(value => !value)},
    ...(!setup ? taskStarters.map(item => ({id: 'starter:' + item.id, label: item.title,
      detail: '常用任务 · ' + item.detail, run: () => insertTaskDraft(item)})) : []),
    ...sections.map(([id, label]) => ({id: `management:${id}`, label: `打开${label}`, run: () => setManagement(id)})),
    ...(project && project !== FREE_PROJECT ? [{id: 'files', label: '打开项目文件树',
      run: () => setPane('files')}] : []),
    ...(task !== null && active && connected && !responding ? [{id: 'stop', label: '停止当前生成', detail: 'Esc',
      run: () => void command({op: 'stop'})}] : []),
    ...[FREE_PROJECT, ...workspace.projects].map(path => ({id: `project:${path}`, label: '切换项目', detail: projectName(path),
      run: () => void select(path, workspace.selected_conversations[path] ?? null)})),
    ...workspace.tasks.map(item => ({id: `task:${item.id}`, label: item.title, detail: `切换对话 · ${projectName(item.project)}`,
      run: () => void select(item.project, item.id)})),
    ...(savingModel || submitting || active ? [] : modelGroups.flatMap(group => group.models.map(item => ({
      id: `model:${item.key}`, label: '切换模型', detail: `${group.label} · ${item.name}${item.key === model ? ' · 当前' : ''}`,
      run: () => void changeModel(item.key),
    })))),
    ...(submitting ? [] : (Object.keys(permissionModes) as PermissionMode[]).map(mode => ({id: `permission:${mode}`,
      label: '切换权限档位', detail: permissionModes[mode].label, run: () => setPermissionMode(mode)}))),
    ...(connected && model && !submitting && !setup ? commandHints(paletteSkills, '/skill ').map(hint => ({
      id: hint.input, label: hint.input.trim(), detail: hint.description, run: () => void send(hint.input),
    })) : []),
  ] : [];

  if (startup.phase !== 'ready') {
    return <div className="window-shell" data-view="startup"><Titlebar/>
      <main className="startup-screen" aria-busy={startup.phase !== 'error'}>
      <div className="startup-brand"><img src={startupIcon} width={36} height={36} alt=""/>LianCode</div>
      {startup.phase === 'error' ? <>
        <p role="alert">{startup.message}</p>
        <div className="startup-actions">
          <button className="primary-button" onClick={() => {
            setWorkspace(null);
            setSession(null);
            setRequestError('');
            setStartupLog(null);
            setStartupAttempt(value => value + 1);
          }}>重试连接</button>
          <button className="secondary-button" onClick={() => {
            void invoke<ServiceLog[]>('desktop_service_log').then(setStartupLog).catch(() =>
              setStartupLog([{op: 'startup', code: 'log_unavailable'}]));
          }}>查看日志</button>
        </div>
        {startupLog && <pre className="startup-log" aria-label="启动日志">{startupLog.length ? startupLog.map(entry =>
          `${entry.time ? new Date(entry.time * 1000).toLocaleTimeString() + '  ' : ''}${entry.op}  ${entry.code}${entry.elapsed_ms === undefined ? '' : `  ${entry.elapsed_ms} ms`}`).join('\n')
          : '本地服务仍在等待就绪。'}</pre>}
      </> : <>
        <div className="startup-spinner" aria-hidden="true"/>
        <p role="status">{startup.phase === 'booting' ? '正在启动应用…' : startup.phase === 'connecting'
          ? '正在启动本地服务…' : '正在加载工作区…'}</p>
      </>}
    </main></div>;
  }

  return <div className="window-shell" data-view={settings ? 'settings' : 'workbench'} data-sidebar={sidebar ? 'wide' : 'rail'}>
    <Titlebar/>
    <div hidden={settings} data-density={preferences?.density} className={`app ${sidebar ? '' : 'sidebar-hidden'} ${pane ? 'inspector-visible' : ''}`}>
    {sidebar ? <aside className="sidebar" aria-label="项目与对话">
      <div className="brand">
        <span className="brand-icon"><Code2 size={19} strokeWidth={2.1}/></span><span>LianCode</span>
        <button className="icon-button" title="收起侧栏 (Ctrl+B)" aria-label="收起侧栏" aria-keyshortcuts="Control+B" onClick={() => setSidebar(false)}><PanelLeftClose size={17}/></button>
      </div>
      <button className="new-chat" disabled={!project || submitting || savingModel || responding} onClick={() => void select(project, null)}>
        <Plus size={17}/> 新建对话 <kbd>Ctrl N</kbd>
      </button>
      <nav className="tree">
        <div className="tree-heading">
          <h2>项目</h2>
          <button className="icon-button" aria-label="打开命令面板" title="命令面板 (Ctrl/Cmd+K)"
            aria-keyshortcuts="Control+K Meta+K" onClick={() => setPicker(true)}><Search size={15}/></button>
          <button className="icon-button" aria-label="添加项目" title="添加项目" disabled={!workspace || submitting || switching || savingModel} onClick={() => void addProject()}><FolderPlus size={16}/></button>
        </div>
        {workspace && <WorkspaceTree workspace={workspace} project={project} task={task} disabled={submitting || savingModel || responding}
          select={(path, id) => void select(path, id)}
          projectMenu={openWorkspaceMenu} taskMenu={(event, item) => openWorkspaceMenu(event, item.project, item)}/>}
      </nav>
      <div className="sidebar-footer">
        <button className="settings-button" onClick={() => openSettings()} disabled={!workspace}><Settings size={16}/> 设置</button>
        {workspace && managementMenu}
        <button className="icon-button" aria-label={`切换${nextLabel}主题`}
          title={`切换${nextLabel}主题`} onClick={() => setTheme(nextTheme)}>{nextTheme === 'dark' ? <Moon size={17}/> : <Sun size={17}/>}</button>
      </div>
    </aside> : <aside className="sidebar sidebar-rail" aria-label="侧栏快捷操作">
      <button className="icon-button" title="展开侧栏 (Ctrl+B)" aria-label="展开侧栏" aria-keyshortcuts="Control+B"
        onClick={() => setSidebar(true)}><PanelLeftOpen size={18}/></button>
      <button className="icon-button" title="项目" aria-label="项目" onClick={() => setSidebar(true)}><FolderOpen size={18}/></button>
      <button className="icon-button" title="对话" aria-label="对话" disabled={!workspace}
        onClick={() => setPicker(true)}><MessageCircle size={18}/></button>
      <div className="rail-footer">
        {workspace && managementMenu}
        <button className="icon-button" title="设置" aria-label="设置" disabled={!workspace}
          onClick={() => openSettings()}><Settings size={18}/></button>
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
          {project && project !== FREE_PROJECT && <button className="icon-button" title="项目文件树" aria-label="项目文件树"
            aria-pressed={pane === 'files'} onClick={() => setPane(pane === 'files' ? null : 'files')}><FolderTree size={17}/></button>}
          <button className={`details-button ${pane ? 'selected' : ''}`} aria-expanded={pane !== null}
            onClick={() => setPane(pane ? null : 'review')}><GitCompareArrows size={15}/> 详情</button>
        </div>
      </header>

      {task !== null && !settings && <BackgroundWorkBar key={task} jobs={currentSession?.snapshot.background_work ?? []}
        events={events} connected={connected} stop={async id => {
          try {await request({op: 'background_work_stop', task, id});}
          catch (error) {showError(error);}
        }}/>}

      <div className="conversation-viewport">
      <div className={`conversation ${empty ? 'empty' : ''}`} ref={conversation} onScroll={scroll}
        aria-label="对话内容" tabIndex={0}
        onWheel={event => {if (event.deltaY < 0 && !event.ctrlKey) pause();}}
        onKeyDown={event => {
          if (event.currentTarget === event.target && ['ArrowUp', 'PageUp', 'Home'].includes(event.key)) pause();
        }}>
        {setup && <Onboarding modelReady={modelReady} projectReady={projectReady}
          pick={() => initializeWorkspace(false)} free={() => initializeWorkspace(true)} openModels={() => openSettings('providers')}/>}
        {empty && !setup && (task === null || currentSession) && <section className="welcome conversation-welcome" data-draft={hasDraft}>
          {project === FREE_PROJECT ? <>
            <img className="conversation-welcome-icon" src={startupIcon} alt=""/>
            <h1>今天想处理什么？</h1>
            <div className="welcome-scope">自由对话
              <DropdownMenu label="绑定项目" disabled={switching || reading || submitting || savingModel}
                trigger={<><FolderPlus size={14}/>绑定项目</>} items={projectChoices}/>
            </div>
          </> : project ? <>
            <span className="conversation-welcome-icon" aria-hidden="true"><FolderOpen size={23}/></span>
            <h1>你想在 <strong>{projectName(project)}</strong> 中构建什么？</h1>
            <p className="welcome-project-path" title={projectPath}>
              {projectPath.length > 44 ? `…${projectPath.slice(-43)}` : projectPath}
            </p>
          </> : <>
            <h1>打开工作台</h1>
            {workspace && <button type="button" className="primary-button" onClick={addProject}><FolderPlus size={16}/> 添加项目</button>}
          </>}
          {project && <div className="task-starters" aria-label="常用任务">
            <div className="task-starters-heading">
              {!hasDraft && <strong>常用任务</strong>}
              <DropdownMenu key={owner} label={hasDraft ? '全部模板' : '更多模板'} alignEnd={!hasDraft}
                trigger={<>{hasDraft ? '全部模板' : '更多模板'}<ChevronDown size={13}/></>}
                items={(hasDraft ? taskStarters : more).map(item => {
                  const Icon = starterIcons[item.id];
                  return {value: item.id, label: item.title, detail: item.detail, icon: <Icon size={15}/>,
                    run: () => insertTaskDraft(item)};
                })}/>
            </div>
            {!hasDraft && <div className="starter-prompts">
              {primary.map(item => {
                const Icon = starterIcons[item.id];
                return <button key={item.id} type="button" onClick={() => insertTaskDraft(item)} title={item.detail}>
                  <strong><Icon size={15}/>{item.title}</strong>
                  <span>{item.detail}</span>
                </button>;
              })}
            </div>}
          </div>}
          {project && !model && <button type="button" className="primary-button" onClick={() => openSettings('providers')}><Settings size={16}/> 配置模型</button>}
        </section>}
        {!empty && <div className="turns" ref={content}>
          {doctorsByTurn.get(-1)?.map(report => <DoctorCard key={report.id} report={report} open={openDoctorSettings}/>)}
          {turns.map((turn, index) => <section className="turn" key={turn.userId ?? index}>
            <div className="user-message"><span>你</span><div>{turn.prompt}</div>
              {turn.userId !== undefined && <button type="button" className="icon-button edit-message" title="编辑并重新发送"
                aria-label="编辑并重新发送" disabled={active || responding || !connected || !model}
                onClick={() => setEditMessage({id: turn.userId!, prompt: turn.prompt})}><Pencil size={14}/></button>}
            </div>
            {turn.steering?.map((instruction, i) => <div className="turn-steer" key={i}><strong>转向指令</strong>{instruction}</div>)}
            {(turn.answer || turn.thinking || turn.tools.length > 0 || turn.replyId || turn.checkpoint || (active && index === turns.length - 1 && !pendingPrompt)) &&
              <div className="assistant-message">
                <div className="assistant-label"><span><Code2 size={15}/></span> Harness
                  {turn.model && <small title={turn.connection ?? turn.model}>{turn.model}{turn.fallback ? ' · 备用模型' : ''}</small>}
                  {active && index === turns.length - 1 && !pendingPrompt && <i className="running-dot"/>}
                  {((turn.replyId !== undefined && turn.userId !== undefined) || turn.checkpoint !== undefined) &&
                    <DropdownMenu label="回复操作" trigger={<MoreHorizontal size={16}/>} className="turn-actions" alignEnd
                      items={[
                        ...(turn.replyId !== undefined && turn.userId !== undefined ? [
                          {value: 'regen', label: '重新生成', disabled: !connected || active || responding || !model,
                            run: () => void branch(turn.userId!, 'regenerate')},
                          {value: 'fork', label: '新建分支', disabled: !connected || active || responding,
                            run: () => void branch(turn.replyId!, 'fork')},
                        ] : []),
                        ...(turn.checkpoint === undefined ? [] : [{value: 'rollback', label: '回滚',
                          disabled: !connected || active || responding, run: () => void previewRollback(turn.checkpoint!)}]),
                      ]}/>}
                </div>
                {turn.thinking && <details className="chat-thinking">
                  <summary>{turn.thinkingLive ? '思考中' : `已思考 ${((turn.thinkingMs ?? 0) / 1000).toFixed(1)} 秒`}</summary>
                  <pre>{turn.thinking}</pre>
                </details>}
                {turn.tools.length > 0 && <TurnTools tools={turn.tools}/>}
                {!turn.reverted && turn.tools.length > 0 && <OfficeArtifacts tools={turn.tools} open={path => void openProjectFile(path)}/>}
                {turn.answer && <div className="markdown">
                  <ReactMarkdown remarkPlugins={[remarkGfm, codeReferences]} skipHtml disallowedElements={['img']}
                    components={{
                      a: ({children, href}) => <span className="markdown-link" title={href}>{children}</span>,
                      pre: ({children}) => <CodeBlock openFile={path => void openProjectFile(path)}
                        onCopied={() => notify('已复制')}>{children}</CodeBlock>,
                    }}>{turn.answer}</ReactMarkdown>
                </div>}
              </div>}
            {doctorsByTurn.get(index)?.map(report => <DoctorCard key={report.id} report={report} open={openDoctorSettings}/>)}
          </section>)}
          {pendingPrompt && <section className="turn"><div className="user-message"><span>你</span><div>{pendingPrompt}</div></div>
            <div className="assistant-label"><span><Code2 size={15}/></span> Harness <i className="running-dot"/></div>
          </section>}
          {showDoctorPending && <p role="status" className="doctor-card">正在体检…</p>}
        </div>}
      </div>
      {detached && !empty && <button type="button" className="conversation-jump" onClick={() => {
        conversation.current?.focus({preventScroll: true});
        returnToTail();
      }}><ArrowDown size={14}/> 回到底部 <i aria-hidden="true"/></button>}
      </div>

      {task !== null && <LiveToolPanel key={task} open={transcript} events={events}
        close={() => setTranscript(false)} openActivity={() => setPane('activity')}/>}

      <div className="compose-area">
        <div className="compose-stack">
          {approval && connected && <ApprovalCard key={approval.approval_id} approval={approval}
            busy={responding} respond={command}/>}
          {connected && retryableReply && <div className="alert" role="status">
            <CircleAlert size={17}/><span>{retryableReply.kind === 'model_incomplete'
              ? '回复中断' : '工具参数无效'}</span>
            <button type="button" className="secondary-button" disabled={!model || submitting}
              onClick={() => void send('请根据原始用户请求与已保存的回复和工具回执继续上一轮。先确认已完成的操作，补齐剩余内容或重新提交有效的工具参数。')}>继续 / 重试</button>
          </div>}
          {connected && !active && (status === '已暂停' || status === '已拒绝' ||
            (status === '失败' && outcome.detail && !retryableReply && (!lastError || lastError.seq <= recentInput))) &&
            <div className={status === '已暂停' ? 'alert paused' : 'alert'} role="status">
            {status === '已暂停' ? <CirclePause size={17}/> : <CircleAlert size={17}/>}
            <span>{outcome.detail ? status + ' · ' + outcome.detail : status}</span>
            {status === '失败' && <button type="button" className="secondary-button" onClick={() => setPane('activity')}>查看详情</button>}
            {status === '已暂停' && <button type="button" className="secondary-button" disabled={!model || submitting}
              onClick={() => {
                setPrompt(previous => previous.trim() ? previous :
                  '请从已保存的进度继续，先核对上次的执行结果，再完成剩余工作。如有失败，请先分析原因再重试。');
                window.requestAnimationFrame(() => {
                  const input = composer.current;
                  input?.focus();
                  if (input) input.setSelectionRange(input.value.length, input.value.length);
                });
              }}>准备继续</button>}
          </div>}
          {connected && status === '已中断' && <div className="alert" role="status">
            <CircleAlert size={17}/><span>任务中断</span>
            <button type="button" className="secondary-button" disabled={!model || submitting}
              onClick={() => void send('请从已保存的会话和任务状态继续上次中断的工作。先检查工具回执、工作区改动和团队状态，再决定后续操作。不要直接重复结果未知的操作。')}>恢复任务</button>
          </div>}
          {requestError && <div className="alert" role="alert"><CircleAlert size={15}/>
            <span>{requestError}</span>
            {retrySelection && <button type="button" className="secondary-button" disabled={switching || submitting || reading || savingModel}
              onClick={() => void select(retrySelection.project, retrySelection.task, retrySelection.action)}>重试切换</button>}
            {workspace && retryConnection && !retrySelection && <button className="secondary-button" onClick={() => {
              void request<Workspace>({op: 'workspace'}).then(data => {
                setWorkspace(data);
                window.dispatchEvent(new Event('liancode-reconnect'));
                setRequestError('');
              }).catch(showError);
            }}>{requestError.includes('result_unknown') ? '核对状态' : '重试连接'}</button>}
            <button className="icon-button" aria-label="关闭提示" onClick={() => setRequestError('')}><X size={16}/></button>
          </div>}
          {lastError && lastError.seq > recentInput && !requestError &&
            <div className="alert" role="status"><InfoPopover label="执行错误" trigger="执行失败" side="up">
              {String(lastError.data)}
            </InfoPopover></div>}
          <form className="composer" onSubmit={event => {event.preventDefault(); void send(prompt, undefined, true);}}
            onDragOver={event => {if (event.dataTransfer.types.includes('Files')) event.preventDefault();}}
            onDrop={event => {
              if (!event.dataTransfer.files.length) return;
              event.preventDefault();
              if (project) void attachFiles(Array.from(event.dataTransfer.files));
            }}>
            {commands && !mention && <Popover anchor={composer} keepOpen={commandTrigger} side="up" close={restore => {
              setCommands(null); if (restore) composer.current?.focus();
            }}>
              <MenuItems label="可用指令" kind="listbox" id="slash-options" takeFocus={false} active={hintIndex} onActive={setCommandIndex}
                items={hints.map(hint => ({value: hint.input, label: hint.input.trim(), detail: hint.description, icon: <Terminal size={15}/>}))}
                choose={item => {setPrompt(item.value); setCommands(null); composer.current?.focus();}}>
                {!hints.length && <p className="overlay-note">暂无匹配指令</p>}
              </MenuItems>
            </Popover>}
            {mention && <Popover anchor={composer} side="up" close={restore => {
              setMention(null); if (restore) composer.current?.focus();
            }}>
              <MenuItems label="上下文引用" kind="listbox" id="context-options" takeFocus={false} active={contextIndex} onActive={setContextIndex}
                items={contextItems.map((item, index) => ({value: String(index), label: item.name,
                  detail: {file: '文件', directory: '目录', diff: 'Git', output: '输出'}[item.kind],
                  icon: item.kind === 'directory' ? <FolderOpen size={15}/> : item.kind === 'diff' ? <GitCompareArrows size={15}/>
                    : item.kind === 'output' ? <Terminal size={15}/> : <Code2 size={15}/> }))}
                choose={item => insertReference(contextItems[Number(item.value)])}>
                {contextLoading && <p className="overlay-note" role="status">正在查找…</p>}
                {!contextLoading && !contextItems.length && <p className="overlay-note" role="status">没有匹配的上下文</p>}
              </MenuItems>
            </Popover>}
            {attachments.length > 0 && <ul className="attachment-chips" aria-label="本轮附加的上下文">
              {attachments.map((item, index) => <li key={`${item.kind}:${item.name}:${index}`}>
                <span title={item.name}>{item.kind === 'image' || item.kind === 'text' ? item.name : `@${item.name}`}</span>
                <button type="button" className="icon-button" aria-label={`移除 ${item.name}`}
                  onClick={() => setAttachments(previous => previous.filter((_, position) => index !== position))}><X size={13}/></button>
              </li>)}
            </ul>}
            {reading && <p className="muted" role="status">正在读取附件…</p>}
            {attachmentError && <p className="attachment-error" role="status">{attachmentError}</p>}
            <textarea aria-label="消息" placeholder={active ? '输入补充说明，回车加入下一轮…'
              : setup || !project ? '输入 /doctor 检查环境…' : '输入消息，@ 引用…'} rows={1} ref={composer}
              aria-controls={mention ? 'context-options' : commands ? 'slash-options' : undefined}
              aria-activedescendant={mention && contextItems.length ? `context-options-${contextIndex}`
                : commands && hintIndex >= 0 ? `slash-options-${hintIndex}` : undefined}
              value={prompt}
              onChange={event => {
                history.current = null;
                setCommandIndex(0);
                setPrompt(event.target.value);
                setMention(mentionAt(event.target.value, event.target.selectionStart));
              }}
              onClick={event => setMention(mentionAt(event.currentTarget.value, event.currentTarget.selectionStart))}
              onPaste={event => {
                const images = Array.from(event.clipboardData.files).filter(file => file.type.startsWith('image/'));
                if (images.length) {
                  event.preventDefault();
                  void attachFiles(images);
                }
              }}
              onKeyDown={event => {
                if (event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) return;
                if (event.key === 'Enter' && !event.shiftKey && (localInput || prompt.trim() === '/compact')) {
                  event.preventDefault();
                  void send(prompt, undefined, true);
                  return;
                }
                if (!event.shiftKey && event.key === 'Tab' && (mention || commands)) {
                  const target = mention ? (contextItems.length ? `context-options-${contextIndex}` : '')
                    : hintIndex >= 0 ? `slash-options-${hintIndex}` : '';
                  if (target) {
                    event.preventDefault();
                    document.getElementById(target)?.focus();
                    return;
                  }
                }
                if (commands && !mention && !event.shiftKey) {
                  const result = mentionKey(event.key, Math.max(0, hintIndex), hints.length);
                  if (result) {
                    event.preventDefault();
                    if (result.action === 'close') setCommands(null);
                    if (result.action === 'move') setCommandIndex(result.index);
                    if (result.action === 'insert') {setPrompt(hints[result.index].input); setCommands(null);}
                    return;
                  }
                }
                if (mention && !event.shiftKey) {
                  const result = mentionKey(event.key, contextIndex, contextItems.length);
                  if (result || event.key === 'Enter') {
                    event.preventDefault();
                    if (result?.action === 'close') setMention(null);
                    if (result?.action === 'move') setContextIndex(result.index);
                    if (result?.action === 'insert') insertReference(contextItems[result.index]);
                    return;
                  }
                }
                if ((event.key === 'ArrowUp' || event.key === 'ArrowDown') &&
                    !event.shiftKey && !event.altKey && !event.ctrlKey && !event.metaKey) {
                  const {selectionStart, selectionEnd} = event.currentTarget;
                  const previous = event.key === 'ArrowUp';
                  const boundary = previous ? !prompt.slice(0, selectionStart).includes('\n') :
                    !prompt.slice(selectionEnd).includes('\n');
                  if (selectionStart === selectionEnd && (boundary || history.current)) {
                    const result = historyStep(sentPrompts, history.current, prompt, previous ? -1 : 1);
                    if (result) {
                      event.preventDefault();
                      history.current = result.cursor;
                      setPrompt(result.text);
                      setMention(null);
                      return;
                    }
                  }
                }
                if (event.key === 'Enter' && !event.shiftKey) {
                  event.preventDefault();
                  void send(prompt, undefined, true);
                }
              }}/>
            <div className="composer-toolbar">
              <button ref={commandTrigger} type="button" className="icon-button" aria-label="可用指令" title="可用指令"
                disabled={!connected} aria-expanded={commands !== null} onClick={() => void openCommands()}><Terminal size={16}/></button>
              {modelGroups.length ? <ModelPicker key={owner} groups={modelGroups} value={model}
                disabled={submitting || active || savingModel || switching} onChange={value => void changeModel(value)}
                onOpen={() => void refreshModels().catch(showError)}/>
                : <button className="model-select overlay-trigger" type="button" disabled={!workspace} onClick={() => openSettings('providers')}>
                  <Code2 size={15}/> 选择模型 <ChevronDown size={13}/></button>}
              <SelectMenu label="此窗口的权限档位" className={`model-select permission-select permission-${permissionMode}`}
                side="up" value={permissionMode} disabled={submitting} icon={<PermissionIcon size={16}/>}
                onChange={value => setPermissionMode(value as PermissionMode)}
                options={(Object.keys(permissionModes) as PermissionMode[]).map(value => {
                  const {label, icon: Icon, description} = permissionModes[value];
                  return {value, label, icon: <Icon size={15}/>, detail: description};
                })}/>
              {selectedModel && <InfoPopover label="模型能力" trigger={<Layers size={15}/>} side="up">
                <ModelMetadata model={selectedModel}/>
              </InfoPopover>}
              <span className="composer-spacer"/>
              {active && <>
                <button type="submit" className="secondary-button" aria-label="加入下一轮"
                  disabled={!connected || !prompt.trim() || submitting || switching || reading}>排队</button>
                <button type="button" className="secondary-button" disabled={!connected || !prompt.trim() || submitting || switching || reading}
                  onClick={() => void send(prompt, undefined, true, 'steer')}>转向</button>
              </>}
              <button type={active ? 'button' : 'submit'} className="send-button" data-running={active}
                disabled={!connected || switching || reading || (task !== null && !currentSession) ||
                  (active ? responding : localInput ? Boolean(doctorPending && prompt.trim() === '/doctor') :
                  setup || !project || !model || (!prompt.trim() && !attachments.length) || submitting || savingModel)}
                aria-label={active ? '停止执行' : '发送消息'} title={active ? '停止执行' : '发送消息 (Enter)'}
                onClick={active ? () => void command({op: 'stop'}) : undefined}>
                <ArrowUp className="send-arrow" size={19} aria-hidden="true"/>
                <Square className="send-stop" size={15} fill="currentColor" aria-hidden="true"/>
              </button>
            </div>
          </form>
          <footer className="compose-status compact-status">
            <span role="status" data-status={connected ? status : undefined} title={connected ? status : '正在重连本地服务'}><i className={active && connected ? 'live' : ''}/>
              {!connected ? '重连中' : switching ? '切换中' : active && !approval ? '运行中' : status}</span>
            {task !== null && <button className="icon-button" type="button" aria-expanded={transcript} aria-controls="live-tool-panel" aria-keyshortcuts="Control+T"
              aria-label="实时工具详情" title="实时工具详情 (Ctrl+T)" onClick={() => setTranscript(!transcript)}><Terminal size={14}/></button>}
            {selectedModel && <>
              {!settings && <ContextGauge key={task ?? 'draft'} metrics={metrics} threshold={preferences?.compact_percent ?? currentSession?.snapshot.compact_percent}
                canCompact={connected && currentSession !== null && !active && !submitting && !savingModel && !compactBusy}
                busy={compactBusy} outcome={compaction === 'saved' ? null : compaction}
                compact={() => void send('/compact', undefined, false, 'queue', true)}/>}
              <button type="button" className="usage-badges" onClick={() => setPane('usage')}
                aria-label="查看用量" title={`缓存及费用 · ${spend.label}`}>
                <span><Database size={12}/>Hit {metrics.cache === null ? '—' : `${Math.round(metrics.cache)}%`}</span>
                <span><Coins size={12}/>{compactSpend}</span>
              </button>
            </>}
            <span className="composer-spacer"/>
            {(searchDiagnostic?.message || budgetAlerts.length > 0 || selectedModel?.tool_calling === false) &&
              <InfoPopover label="状态提醒" trigger={<><CircleAlert size={14}/>
                {searchDiagnostic?.message ? '搜索' : budgetAlerts.length ? '预算' : '无工具'}</>} side="up" alignEnd>
                {searchDiagnostic?.message && <div><p>{searchDiagnostic.message}</p>
                  <button type="button" onClick={() => openPreferences('search')}>搜索设置</button></div>}
                {budgetAlerts.length > 0 && <div><p>{budgetAlerts.join('。')}</p>
                  <button type="button" onClick={() => openPreferences('budget')}>任务提醒</button></div>}
                {selectedModel?.tool_calling === false && <p role="status">当前模型不支持工具调用，Agent 以无工具模式回复。</p>}
              </InfoPopover>}
            {inputs.length > 0 && <InfoPopover label="待处理指令" trigger={`队列 ${inputs.length}`} side="up" alignEnd>
              {inputs.map(item => <p key={item.id}><strong>{item.kind === 'steer' ? '待转向' : '下一轮'}</strong> {item.prompt}</p>)}
              {!active && <button type="button" disabled={!connected || responding}
                onClick={() => void command({op: 'queue_next'})}>运行下一条</button>}
            </InfoPopover>}
            {projectPath ? <span className="workspace-location">
              <FolderOpen size={13} aria-hidden="true"/>
              <span className="workspace-location-path" title={projectPath}>{projectPath}</span>
              {sourceCount > 0 && <span className="workspace-location-sources">+{sourceCount} 个附加源</span>}
            </span> : project === FREE_PROJECT && <DropdownMenu label="未绑定项目目录"
              disabled={switching || reading || submitting || savingModel} trigger={<><FolderOpen size={13} aria-hidden="true"/>未绑定项目目录</>} items={projectChoices}
              side="up" alignEnd className="workspace-location"/>}
          </footer>
        </div>
      </div>
    </main>

    {pane && <Inspector pane={pane} onPane={setPane} events={events} metrics={metrics} close={() => setPane(null)}
      files={project && project !== FREE_PROJECT ? <ProjectFiles key={project} project={project} request={request}
        changes={changes} revision={fileRevision} open={path => void openProjectFile(path)}/>
        : <p className="muted">打开本地项目后可查看项目文件。</p>}/>}
    {picker && workspace && <CommandPalette commands={palette} close={() => setPicker(false)}/>}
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
    {workspaceMenu && <Popover anchor={workspaceMenuAnchor} point={workspaceMenu.point} close={restore => {
      setWorkspaceMenu(null);
      if (restore) workspaceMenuAnchor.current?.focus();
    }}>
      <MenuItems label="工作区操作" choose={item => {
        setWorkspaceMenu(null);
        workspaceMenuAnchor.current?.focus();
        item.run?.();
      }} items={[
        ...(workspaceMenu.task ? [
          {value: 'rename', label: '重命名对话', icon: <Pencil size={15}/>,
            run: () => setRename({id: workspaceMenu.task!.id, title: workspaceMenu.task!.title})},
          {value: 'move', label: '移动对话', icon: <FolderOpen size={15}/>, run: () => {
            setMoveTarget(workspaceMenu.project === FREE_PROJECT ? workspace?.projects[0] ?? FREE_PROJECT : FREE_PROJECT);
            setWorkspaceAction({kind: 'move', project: workspaceMenu.project, task: workspaceMenu.task!.id, title: workspaceMenu.task!.title});
          }},
        ] : [
          {value: 'sources', label: '编辑项目源', icon: <FolderOpen size={15}/>, run: () => {
            const path = workspaceMenu.project;
            setEditor({create: false, initial: workspace?.project_details?.[path] ?? {path, name: baseName(path), sources: []}});
          }},
          {value: 'rename-project', label: '重命名项目', icon: <Pencil size={15}/>, run: () => {
            const path = workspaceMenu.project;
            setEditor({create: false, initial: workspace?.project_details?.[path] ?? {path, name: baseName(path), sources: []}});
          }},
        ]),
        {value: 'delete', label: workspaceMenu.task ? '删除对话' : '删除项目', icon: <Trash2 size={15}/>, danger: true, run: () =>
          setWorkspaceAction({kind: workspaceMenu.task ? 'delete' : 'delete-project', project: workspaceMenu.project,
            task: workspaceMenu.task?.id, title: workspaceMenu.task?.title ?? projectName(workspaceMenu.project)})},
      ]}/>
    </Popover>}
    {editMessage && <div className="modal-backdrop"><form className="modal message-edit-modal" role="dialog"
      aria-modal="true" aria-labelledby="message-edit-title" onSubmit={event => {
        event.preventDefault();
        if (!responding && editMessage.prompt.trim()) void branch(editMessage.id, 'edit', editMessage.prompt);
      }}>
      <header className="modal-header"><h2 id="message-edit-title">编辑重发</h2></header>
      <p>保存为新分支。</p>
      <textarea autoFocus aria-label="编辑用户消息" value={editMessage.prompt}
        onChange={event => setEditMessage({...editMessage, prompt: event.target.value})}/>
      {requestError && <p className="feedback" role="alert">{requestError}</p>}
      <footer className="modal-actions">
        <button type="button" className="secondary-button" disabled={responding} onClick={() => setEditMessage(null)}>取消</button>
        <button className="primary-button" disabled={responding || !editMessage.prompt.trim()}>发送到新分支</button>
      </footer>
    </form></div>}
    {openedFile && <FilePreviewDialog key={openedFile.path} file={openedFile} agent={changes.get(openedFile.path)}
      quote={switching || reading || submitting ? undefined : () => {
        const quote = officePreviewAttachment(openedFile, attachments);
        updateDraft(draft => ({...draft, attachments: [...draft.attachments, quote], error: ''}));
        setOpenedFile(null);
        setMention(null);
        notify('已附加正文，尚未发送');
        requestAnimationFrame(() => composer.current?.focus());
      }}
      close={() => setOpenedFile(null)} open={project === FREE_PROJECT && !openedFile.office ? undefined : async editor => {
        await request({op: 'project_file_open', project, task, path: openedFile.path, editor});
      }}/>}
    {undo && <div className="modal-backdrop"><section className="modal" role="dialog" aria-modal="true" aria-labelledby="rollback-title">
      <header className="modal-header"><h2 id="rollback-title">回滚此轮</h2>
        <button type="button" className="icon-button" aria-label="关闭回滚预览" disabled={responding}
          onClick={() => setUndo(null)}><X size={18}/></button></header>
      <p>还原下列文件。此轮新增文件将移除。</p>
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
      {workspaceAction.kind === 'move' ? <div className="select-field">目标<SelectMenu label="移动目标" value={moveTarget}
        options={[{value: FREE_PROJECT, label: '自由对话'}, ...(workspace?.projects ?? []).map(path => ({value: path, label: projectName(path)}))]}
        onChange={setMoveTarget}/></div> : <p className="muted">{workspaceAction.kind === 'delete-project'
          ? '对话将移到自由对话，未创建会话的新草稿会移除。本地文件保留。' : '对话及草稿将从列表移除，历史日志保留在本机。'}</p>}
      {workspaceAction.kind !== 'delete' && <p className="muted">移动后，草稿中的项目文件、目录及 Git 引用需重新添加。</p>}
      {requestError && <p className="feedback" role="alert">{requestError}</p>}
      <footer className="modal-actions"><button className="secondary-button" type="button" onClick={() => setWorkspaceAction(null)}>取消</button>
        <button className="primary-button" disabled={responding || (workspaceAction.kind === 'move' && moveTarget === workspaceAction.project)}>确认</button></footer>
    </form></div>}
  </div>
    {settings && workspace && <SettingsPage section={settingsSection} navigate={setSettingsSection}
      close={closeSettings} values={preferences} save={saveSetting} saved={settingsSaved} onSaved={indicateSaved}
      request={request} project={project} task={task} busyTasks={active || submitting}
      openExtensions={() => setManagement('extensions')} openTools={() => setManagement('catalog')}
      addProvider={() => setCreateProvider(true)}
      providers={<ProviderSettings request={request} running={active} fallbackModels={workspace.models}
        refresh={refreshModels} createRequested={createProvider} onCreateHandled={() => setCreateProvider(false)}
        onSaved={indicateSaved}/>}/>}
    {management === 'extensions' && <ExtensionsPanel project={project || null} task={task} request={request} close={() => setManagement(null)}/>}
    {management === 'memory' && project && <MemoryPanel key={project} project={project} request={request} close={() => setManagement(null)}/>}
    {(management === 'catalog' || management === 'results' || management === 'automation') && project &&
      <ToolsPanel view={management} project={project} task={task} model={model} active={active || submitting} events={events}
        request={request} submit={send} close={() => setManagement(null)}/>}
    <WorkbenchToasts notices={notices} dismiss={dismiss}/>
    {clearConfirm && <ConfirmDialog title="开启新对话" action="继续" message="旧对话会保留。本轮尚未发送的附件将移除。"
      cancel={() => setClearConfirm(false)} confirm={clearConversation}/>}
  </div>;
}

createRoot(document.getElementById('root')!).render(<ThemeProvider><App/></ThemeProvider>);

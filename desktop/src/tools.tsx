import { useCallback, useEffect, useState } from 'react';
import type { FormEvent, ReactNode } from 'react';
import { RefreshCw, X } from 'lucide-react';
import { toolStatus } from './panels';
import { ToolCallCard } from './activity';
import {fileWriteTools} from './activity-data';
import {SelectMenu} from './overlays';
import {EditAction, Help, SearchToggle} from './compact-controls';
import type { SessionEvent } from './session';
import {scheduleFields} from './everyday-tasks';
import type {ScheduleMode} from './everyday-tasks';
import {localScheduleTime, scheduleSummary} from './schedule-display';
import type {ScheduleTiming} from './schedule-display';
import './tools.css';

type View = 'catalog' | 'results' | 'automation';
type Tool = {
  name: string; source: string; description: string; approval: boolean; enabled: boolean; permission: string;
  parameters: {required?: string[]};
};
type ToolResult = {id: string; name: string; status: string; source?: string; duration_ms: number; output: string};
type Direct = {name: string; arguments: Record<string, unknown>};
type Request = <T extends object = object>(operation: Record<string, unknown>) => Promise<T>;
type Submit = (prompt: string, direct?: Direct) => Promise<void | boolean>;
type SchedulePreview = {next_run: string; cron_enabled: boolean};
type PreviewSchedule = (expression: string) => Promise<SchedulePreview>;
type Automation = {
  todos: {content: string; status: string}[];
  tasks: {id: string; subject: string; description: string; status: string; owner: string | null; waiting_for: string[]}[];
  cron_enabled?: boolean;
  schedules: (ScheduleTiming & {id: string; label: string; expression: string; payload: string; missed: number;
    detail?: string; last_fired?: string; last_missed?: string})[];
  jobs: {id: string; label: string; result: string; status: string}[];
  goal: {status: string; condition?: string; evaluations?: number; reason?: string};
  teams: {name: string; role: string; status: string; plan: string; history: {detail: string}[]}[];
  approvals: {id: string; sender: string; text: string; status: string}[];
  worktrees: {task: string; path: string; branch: string}[];
  workflows: string[];
  workflow_runs: {run_id: string; workflow: string; status: string; error?: string; result?: unknown}[];
};

const titles: Record<View, string> = {catalog: '工具目录', results: '工具结果', automation: '自动化'};
const tabs = {
  todos: '待办', tasks: '项目任务', jobs: '后台任务', schedules: '计划', teams: '队友',
  approvals: '计划审批', worktrees: '工作树', workflow_runs: '工作流', goal: '目标',
};
const states: Record<string, string> = {
  pending: '待处理', waiting: '等待到期', idle: '空闲', working: '执行中', queued: '排队中',
  in_progress: '进行中', stopped: '已停止', interrupted: '已中断', rejected: '已拒绝',
  approved: '已批准', required: '需要计划', optional: '按需', active: '进行中', inactive: '未设置',
  impossible: '无法完成', cleared: '已清除', claimed: '已领取', review: '待验收', ready: '就绪',
};
const stateLabel = (status: string) => states[status] ?? toolStatus(status);

export function ToolsPanel({view, project, task, model, active, events, request, submit, close}: {
  view: View; project: string; task: number | null; model: string; active: boolean; events: SessionEvent[];
  request: Request; submit: Submit; close: () => void;
}) {
  const [tools, setTools] = useState<Tool[]>([]);
  const [automation, setAutomation] = useState<Automation | null>(null);
  const [selected, setSelected] = useState('');
  const [args, setArgs] = useState('');
  const [query, setQuery] = useState('');
  const [error, setError] = useState('');
  const [working, setWorking] = useState(false);
  const [revision, setRevision] = useState(0);
  const refresh = useCallback(() => setRevision(value => value + 1), []);
  const previewSchedule = useCallback<PreviewSchedule>(expression => request<SchedulePreview>({
    op: 'automation', project, task, preview_expression: expression,
  }), [request, project, task]);
  const results = events.filter(event => event.kind === 'tool_finished').toReversed();
  const tool = tools.find(row => row.name === selected);
  const remote = tool?.source.startsWith('MCP/');

  useEffect(() => {
    let current = true;
    if (view === 'catalog') {
      request<{tools: Tool[]}>({op: 'tool_catalog', project, task}).then(response => {
        if (current) setTools(response.tools);
      }).catch(error => {if (current) setError(String(error));});
    } else if (view === 'automation' && task !== null) {
      request<Automation>({op: 'automation', project, task}).then(response => {
        if (current) setAutomation(response);
      }).catch(error => {if (current) setError(String(error));});
    }
    return () => {current = false;};
  }, [view, project, task, request, revision, view === 'automation' && active]);

  function selectTool(row: Tool) {
    if (row.name === selected) return;
    setSelected(row.name);
    const sample = row.name === 'create_docx'
      ? {path: '报告.docx', title: '报告', sections: [{heading: '本周进展', paragraphs: ['在这里填写正文。']}]}
      : row.name === 'create_pptx'
      ? {path: '简报.pptx', title: '简报', slides: [{title: '本周进展', bullets: ['在这里填写要点。']}]}
      : Object.fromEntries((row.parameters.required ?? []).map(key => [key, '']));
    setArgs(JSON.stringify(sample, null, 2));
  }

  async function run(action: () => Promise<unknown>, refresh = false) {
    setError('');
    setWorking(true);
    try {
      if (await action() === false) {
        setError('提交失败，请查看对话中的提示。');
        return false;
      }
      if (refresh) setRevision(value => value + 1);
      return true;
    } catch (error) {
      setError(error instanceof Error ? error.message : String(error));
      return false;
    } finally {
      setWorking(false);
    }
  }

  function updateTool(value: {enabled: boolean} | {permission: string}) {
    return run(() => request({op: 'tool_setting', project, task, name: tool?.name, ...value}), true);
  }

  async function runPrompt(prompt: string, direct?: Direct) {
    if (await run(() => submit(prompt, direct))) close();
  }

  function invokeTool(event: FormEvent) {
    event.preventDefault();
    if (!tool) return;
    let value: unknown;
    try {
      value = JSON.parse(args);
    } catch {
      setError('参数必须是 JSON 对象。');
      return;
    }
    if (!value || typeof value !== 'object' || Array.isArray(value)) {
      setError('参数必须是 JSON 对象。');
      return;
    }
    void runPrompt(`直接调用工具 ${tool.name}\n${JSON.stringify(value)}`,
      {name: tool.name, arguments: value as Record<string, unknown>});
  }

  return <div className="modal-backdrop" onMouseDown={event => {if (event.currentTarget === event.target) close();}}>
    <section className="modal tools-modal" role="dialog" aria-modal="true" aria-label={titles[view]}>
      <header className="modal-header">
        <h2>{titles[view]}</h2>
        <div className="tools-actions">
          {view !== 'results' && <button className="icon-button" title="刷新" aria-label="刷新"
            onClick={refresh}><RefreshCw size={16}/></button>}
          <button className="icon-button" title="关闭" aria-label="关闭" onClick={close}><X size={18}/></button>
        </div>
      </header>
      {error && <p className="tools-error" role="alert">{error}</p>}
      {view === 'catalog' && <div className="tools-layout">
        <div>
          <SearchToggle label="搜索工具" onClose={() => setQuery('')}><input autoFocus type="search" aria-label="搜索工具"
            placeholder="搜索工具" value={query} onChange={event => setQuery(event.target.value)}/></SearchToggle>
          <div className="tools-list" aria-label="工具列表">
            {tools.filter(row => (row.name + row.source + row.description).toLowerCase().includes(query.toLowerCase())).map(row =>
              <button key={row.name} type="button" aria-pressed={row.name === selected} onClick={() => selectTool(row)}>
                <strong>{row.name}</strong><small>{row.source}{row.enabled ? '' : ' · 已停用'}</small>
              </button>)}
          </div>
        </div>
        {tool ? <section className="tools-form">
          <header className="compact-panel-row"><h3>{tool.name}</h3><small>{tool.source} · {tool.approval ? '逐次审批' : '按规则'}</small>
            <Help label="工具说明">{tool.description}</Help></header>
          <label className="tools-checkbox"><input type="checkbox" role="switch" checked={tool.enabled} disabled={working}
            onChange={event => void updateTool({enabled: event.target.checked})}/>启用此工具</label>
          <div className="select-field">项目权限<SelectMenu label="项目权限" value={tool.permission}
            disabled={!project || working} onChange={permission => void updateTool({permission})}
            options={[{value: '', label: '默认'}, {value: remote ? 'allow' : 'ask',
              label: remote ? '允许并每次询问' : '每次询问'},
              ...(fileWriteTools.includes(tool.name) ? [{value: 'assist', label: '自动批准工作区内修改'}] : []),
              {value: 'deny', label: '拒绝'}]}/></div>
          <details className="detail"><summary>参数定义</summary><pre className="tools-output">{JSON.stringify(tool.parameters, null, 2)}</pre></details>
          <EditAction label="调用工具">
            <form className="tools-form" onSubmit={invokeTool}>
              <label>参数 JSON<textarea autoFocus rows={5} value={args} onChange={event => setArgs(event.target.value)}/></label>
              <div className="tools-actions"><button className="primary-button" disabled={working || active || task === null || !model || !tool.enabled
                || (remote ? tool.permission !== 'allow' : tool.permission === 'deny')}>调用</button>
                {(task === null || !model) && <span className="muted">选择对话和模型</span>}</div>
            </form>
          </EditAction>
        </section> : <p className="muted">选择工具</p>}
      </div>}
      {view === 'results' && (results.length
        ? <div className="tools-records">{results.map(event => {
          const result = event.data as ToolResult;
          return <ToolCallCard compact key={event.seq} tool={{name: result.name, status: result.status,
            source: result.source, duration: result.duration_ms, output: result.output,
            arguments: (event.data as {arguments?: Record<string, unknown>}).arguments}} />;
        })}</div> : <p className="muted">当前对话还没有工具执行结果。</p>)}
      {view === 'automation' && (task === null ? <p className="muted">请选择一个对话。</p> : automation &&
        <AutomationPanel data={automation} model={model} working={working} active={active}
          previewSchedule={previewSchedule} refresh={refresh}
          action={(action, values = {}) => run(() => request({op: 'automation_action', project, task, action, ...values}), true)}
          submit={runPrompt}/>)}
    </section>
  </div>;
}

function ScheduleForm({working, model, create, previewSchedule}: {
  working: boolean; model: string; create: (data: Record<string, unknown>) => Promise<boolean>;
  previewSchedule: PreviewSchedule;
}) {
  const [mode, setMode] = useState<ScheduleMode>('once');
  const [time, setTime] = useState('08:00');
  const [custom, setCustom] = useState('');
  const [revision, setRevision] = useState(0);
  const [response, setResponse] = useState<{expression: string; value?: SchedulePreview; error?: string}>();
  let rule: ReturnType<typeof scheduleFields> | undefined;
  let validation = '';
  try {
    rule = scheduleFields(mode, time, custom);
  } catch (error) {
    validation = error instanceof Error ? error.message : '计划时间无效。';
  }
  const expression = rule?.expression;
  const preview = response?.expression === expression ? response : undefined;
  const target = preview?.value?.next_run;

  useEffect(() => {
    setResponse(undefined);
    if (!expression) return;
    let current = true;
    const timer = window.setTimeout(async () => {
      try {
        const value = await previewSchedule(expression);
        if (!localScheduleTime(value.next_run)) throw new Error('无法取得计划时间。');
        if (current) setResponse({expression, value});
      } catch (error) {
        if (current) setResponse({expression, error: error instanceof Error ? error.message : '无法预览计划。'});
      }
    }, 180);
    return () => {current = false; window.clearTimeout(timer);};
  }, [expression, previewSchedule, revision]);

  // Do not replace an expired one-shot with tomorrow while the user is still typing.
  useEffect(() => {
    if (!target || !expression) return;
    const remaining = Date.parse(target) - Date.now();
    if (remaining > 2_147_483_647) return;
    const timer = window.setTimeout(() => setResponse({expression, error: '预览时间已过，请重新确认。'}), remaining);
    return () => window.clearTimeout(timer);
  }, [target, expression]);

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (working || !model || !rule || !target) return;
    const form = event.currentTarget;
    const values = new FormData(form);
    const ok = await create({label: values.get('label'), payload: values.get('payload'), model, ...rule,
      one_shot: rule.one_shot || values.has('one_shot'), expected_next_run: target});
    if (ok) {
      form.reset();
      setMode('once');
      setTime('08:00');
      setCustom('');
    }
    setRevision(value => value + 1);
  }
  return <form className="tools-form" onSubmit={event => void save(event)}>
    <label>名称<input name="label" disabled={working} required/></label>
    <div className="tools-inline">
      <div className="select-field">频率<SelectMenu label="频率" value={mode} disabled={working} onChange={value => {
        if (value === 'custom' && !custom && expression) setCustom(expression);
        setMode(value as ScheduleMode);
      }} options={[{value:'once', label:'下一次'}, {value:'daily', label:'每天'},
        {value:'weekdays', label:'工作日（周一至周五）'}, {value:'custom', label:'自定义 Cron'}]}/></div>
      {mode === 'custom'
        ? <label>Cron（本地时间）<input name="expression" placeholder="0 8 * * *" value={custom}
          onChange={event => setCustom(event.target.value)} disabled={working} required/></label>
        : <label>本地时间<input name="time" type="time" value={time}
          onChange={event => setTime(event.target.value)} disabled={working} required/></label>}
    </div>
    {mode === 'custom' && <label className="tools-checkbox"><input type="checkbox" name="one_shot"
      disabled={working}/>只执行一次</label>}
    <div className="schedule-preview" role="status">
      {validation || preview?.error ? <>
        <span className="tools-error">{validation || preview?.error}</span>
        {preview?.error && <button type="button" className="secondary-button"
          onClick={() => setRevision(value => value + 1)}>重新预览</button>}
      </> : <>
        <span>下次执行（本地）</span>
        {target ? <time dateTime={target}>{localScheduleTime(target)}</time> : '计算中…'}
        {preview?.value?.cron_enabled === false && <span>定时任务已暂停</span>}
      </>}
    </div>
    <label>到期执行内容<textarea name="payload" rows={3} disabled={working} required/></label>
    <p className="muted">同一对话的计划共用所选模型。桌面服务运行时仅用只读工具，错过的时段不补跑。</p>
    <div className="tools-actions"><button className="primary-button" disabled={working || !model || !target}>
      {working ? '正在创建…' : '新建计划'}</button>
      {!model && <span className="muted">请先选择模型</span>}</div>
  </form>;
}

function AutomationPanel({data, model, working, active, action, submit, previewSchedule, refresh}: {
  data: Automation; model: string; working: boolean; active: boolean;
  action: (action: string, values?: Record<string, unknown>) => Promise<boolean>;
  submit: Submit; previewSchedule: PreviewSchedule; refresh: () => void;
}) {
  const [tab, setTab] = useState<keyof typeof tabs>('todos');
  useEffect(() => {
    if (tab !== 'schedules' || working) return;
    const due = data.schedules.some(row => row.next_run || row.status === 'running' || row.status === 'pending');
    if (!due) return;
    const timer = window.setInterval(() => {if (!document.hidden) refresh();}, 15_000);
    return () => window.clearInterval(timer);
  }, [tab, data.schedules, working, refresh]);
  const cannotRun = working || active || !model;
  const taskTitle = (id: string) => data.tasks.find(item => item.id === id)?.subject ?? id;
  const invoke = (label: string, name: string, args: Record<string, unknown>) => submit(label, {name, arguments: args});

  function form(handler: (values: FormData) => Promise<unknown>, reset = false) {
    return (event: FormEvent<HTMLFormElement>) => {
      event.preventDefault();
      const target = event.currentTarget;
      void handler(new FormData(target)).then(ok => {if (reset && ok) target.reset();});
    };
  }

  const button = (label: string, run: () => unknown, disabled = working) =>
    <button type="button" className="secondary-button" disabled={disabled} onClick={run}>{label}</button>;

  function record(key: string | number, title: string, status?: string, details?: ReactNode, actions?: ReactNode) {
    return <article className="tools-record" key={key}>
      <header><strong>{title}</strong>{status && <small>{stateLabel(status)}</small>}</header>
      {details && <details className="tools-record-detail"><summary>详情</summary>{details}</details>}
      {actions && <div className="tools-actions">{actions}</div>}
    </article>;
  }

  return <>
    <nav className="pane-tabs tools-tabs" aria-label="自动化分类">{Object.entries(tabs).map(([value, label]) =>
      <button type="button" key={value} className={tab === value ? 'selected' : ''} aria-pressed={tab === value}
        onClick={() => setTab(value as keyof typeof tabs)}>{label}</button>)}</nav>
    <div className="tools-records">
      {Array.isArray(data[tab]) && data[tab].length === 0 && <p className="muted">暂无记录。</p>}
      {tab === 'todos' && <>
        <EditAction label="添加待办" disabled={working}><form className="tools-inline" onSubmit={form(values => action('todo_add', {content: values.get('content')}), true)}>
          <input name="content" aria-label="待办内容" placeholder="待办内容" required/>
          <button className="primary-button" disabled={working}>添加</button>
        </form></EditAction>
        {data.todos.map(({content, status}, index) => record(index, content, status, null, <>
          {button('进行中', () => action('todo_status', {index, content, status: 'in_progress'}), working || status === 'in_progress')}
          {button('完成', () => action('todo_status', {index, content, status: 'completed'}), working || status === 'completed')}
          {button('移除', () => action('todo_status', {index, content, status: null}))}
        </>))}
      </>}
      {tab === 'tasks' && <>
        <EditAction label="新建任务" disabled={working}><form className="tools-form" onSubmit={form(values => action('task_create', Object.fromEntries(values)), true)}>
          <label>标题<input name="subject" required/></label>
          <label>说明<textarea name="description" rows={2}/></label>
          <div><button className="primary-button" disabled={working}>新建</button></div>
        </form></EditAction>
        {data.tasks.map(row => record(row.id, row.subject, row.status, <>
          {row.description && <p>{row.description}</p>}
          {row.owner && <p>负责人 · {row.owner}</p>}
          {!!row.waiting_for.length && <p>等待 · {row.waiting_for.map(taskTitle).join('、')}</p>}
        </>, <>
          {row.status === 'pending' && data.tasks.length > 1 && <EditAction label="添加依赖" disabled={working}><form className="tools-inline"
            onSubmit={form(values => action('task_dependency', {key: row.id, dependency: values.get('dependency')}))}>
            <SelectMenu name="dependency" label={`${row.subject}的前置任务`} required
              options={[{value: '', label: '选择前置任务'},
                ...data.tasks.filter(other => other.id !== row.id).map(other => ({value: other.id, label: other.subject}))]}/>
            <button className="secondary-button" disabled={working}>添加</button>
          </form></EditAction>}
          {row.status === 'pending' && button('领取', () => action('task_claim', {key: row.id}), working || !!row.waiting_for.length)}
          {row.status === 'in_progress' && button('完成', () => action('task_complete', {key: row.id}))}
        </>))}
      </>}
      {tab === 'jobs' && data.jobs.map(row => record(row.id, row.label, row.status, row.result))}
      {tab === 'schedules' && <>
        <EditAction label="新建计划" disabled={working}>
          <ScheduleForm working={working} model={model} previewSchedule={previewSchedule}
            create={values => action('cron_create', values)}/>
        </EditAction>
        {data.schedules.map(row => {
          const {next, result} = scheduleSummary(row, data.cron_enabled);
          return <article className="tools-record" key={row.id}>
            <header><strong>{row.label}</strong><small>{row.one_shot ? '单次' : '重复'}</small></header>
            <dl className="schedule-facts">
              <div><dt>下次执行</dt><dd title="本地时间">{next}</dd></div>
              <div><dt>上次结果</dt><dd>{result}</dd></div>
            </dl>
            <details className="tools-record-detail"><summary>详情</summary>
              <p>Cron（本地时间） · <code>{row.expression}</code></p>
              {row.last_fired && <p>最近触发 · {localScheduleTime(row.last_fired)}</p>}
              {row.missed > 0 && <p>错过 {row.missed} 次{row.last_missed && ' · ' + localScheduleTime(row.last_missed)}</p>}
              <p>{row.payload}</p>{row.detail && <p>{row.detail}</p>}
              {button('移除计划', () => action('cron_remove', {key: row.id}))}
            </details>
          </article>;
        })}
      </>}
      {tab === 'goal' && <>
        {record('goal', data.goal.condition || '暂无目标', data.goal.status, <>
          {data.goal.evaluations != null && <p>评估次数 · {data.goal.evaluations}</p>}{data.goal.reason && <p>{data.goal.reason}</p>}
        </>, data.goal.status !== 'inactive' && data.goal.status !== 'cleared' &&
          button('清除目标', () => action('goal_clear'), working || active))}
        <EditAction label="设置目标" disabled={cannotRun}><form className="tools-form" onSubmit={form(values => submit('/goal\n' + values.get('condition')))}>
          <label>可验证的完成条件<textarea name="condition" rows={3} required/></label>
          <div><button className="primary-button" disabled={cannotRun}>执行</button></div>
        </form></EditAction>
      </>}
      {tab === 'teams' && <>
        <EditAction label="创建队友" disabled={cannotRun}><form className="tools-form" onSubmit={form(values => invoke('创建队友', 'team_spawn',
          {name: values.get('name'), role: values.get('role'), require_plan: values.has('require_plan')}))}>
          <label>队友名称<input name="name" required/></label>
          <label>职责说明<textarea name="role" rows={2} required/></label>
          <label className="tools-checkbox"><input type="checkbox" role="switch" name="require_plan" defaultChecked/>要求计划审批</label>
          <div><button className="primary-button" disabled={cannotRun}>创建</button></div>
        </form></EditAction>
        {data.teams.map(row => record(row.name, row.name, row.status, <>
          <p>{row.role} · {stateLabel(row.plan)}</p>
          {row.history.slice(-6).map(({detail}, index) => <p key={index}>{detail}</p>)}
        </>, <>
          <EditAction label="发消息" disabled={cannotRun}><form className="tools-inline" onSubmit={form(values => invoke(`发消息给 ${row.name}`, 'team_send',
            {recipient: row.name, text: values.get('text')}))}>
            <input name="text" aria-label={`发给 ${row.name} 的消息`} placeholder="消息内容" required/>
            <button className="secondary-button" disabled={cannotRun}>发送</button>
          </form></EditAction>
          {button('请求退出', () => invoke(`请求 ${row.name} 退出`, 'team_shutdown',
            {recipient: row.name, text: '请完成清理并退出'}), cannotRun || row.status === 'stopped')}
          {button('推进队友', () => invoke(`推进队友 · ${row.name}`, 'team_poll', {name: row.name}),
            cannotRun || row.status === 'stopped' || row.status === 'interrupted')}
        </>))}
      </>}
      {tab === 'approvals' && data.approvals.map(row => record(row.id, row.sender, row.status, row.text, <>
        {button('批准计划', () => invoke(`批准 ${row.sender} 的计划`, 'team_plan_respond',
          {key: row.id, accept: true, reason: '用户批准'}), cannotRun)}
        <EditAction label="拒绝计划" disabled={cannotRun}><form className="tools-inline" onSubmit={form(values => invoke(`拒绝 ${row.sender} 的计划`, 'team_plan_respond',
          {key: row.id, accept: false, reason: values.get('reason')}))}>
          <input name="reason" aria-label="拒绝原因" placeholder="拒绝原因"/>
          <button className="secondary-button" disabled={cannotRun}>拒绝</button>
        </form></EditAction>
      </>))}
      {tab === 'worktrees' && data.worktrees.map(row => record(row.task, taskTitle(row.task), undefined, <>
        <p>{row.branch} · {row.path}</p>
      </>, button('清理工作树', () => invoke('清理任务工作树', 'worktree_remove', {task_id: row.task}), cannotRun)))}
      {tab === 'workflow_runs' && <>
        <EditAction label="运行工作流" disabled={cannotRun || !data.workflows.length}><form className="tools-form" onSubmit={form(values => {
          const name = String(values.get('name'));
          return invoke(`运行工作流 · ${name}`, 'workflow_run',
            {name, args: {[name === 'review-changes' ? 'changes' : 'input']: values.get('input')}});
        })}>
          <div className="select-field">工作流<SelectMenu name="name" label="工作流" required
            options={data.workflows.map(name => ({value: name, label: name}))}/></div>
          <label>输入材料<textarea name="input" rows={3}/></label>
          <div><button className="primary-button" disabled={cannotRun || !data.workflows.length}>运行</button></div>
        </form></EditAction>
        {data.workflow_runs.map(row => record(row.run_id, row.workflow, row.status,
          row.error || (row.result != null && JSON.stringify(row.result, null, 2)),
          button('恢复运行', () => invoke(`恢复工作流 · ${row.workflow}`, 'workflow_run',
            {name: row.workflow, resume_from_run_id: row.run_id}), cannotRun)))}
      </>}
    </div>
  </>;
}

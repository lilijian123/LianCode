import {useEffect, useState} from 'react';
import type {ReactNode} from 'react';
import {getVersion} from '@tauri-apps/api/app';
import {invoke} from '@tauri-apps/api/core';
import {ArrowLeft, Boxes, Brain, Check, Database, Search, Settings, ShieldCheck, SlidersHorizontal} from 'lucide-react';
import {SelectMenu} from './overlays';
import {fileWriteTools} from './activity-data';
import {ThemeSettings} from './theme';
import {WorkbenchPreferences} from './workbench-preferences';
import type {WorkbenchRequest} from './onboarding';
import './settings-page.css';

const sections = {
  general: ['通用与外观', Settings],
  providers: ['模型与供应商', SlidersHorizontal],
  safety: ['权限与安全', ShieldCheck],
  context: ['上下文与记忆', Brain],
  automation: ['扩展与自动化', Boxes],
  storage: ['存储与关于', Database],
} as const;

export type SettingsSection = keyof typeof sections;
export const defaultSettings = {
  density: 'standard', code_size: 12, window_permission: 'ask', auto_title: true, desktop_notifications: true,
  diff_baseline: true, snapshots: true, snapshot_days: 0, compact_percent: 80,
  project_rules: true, project_memory: true, skills_auto: true, mcp_enabled: true,
  agents_enabled: true, cron_enabled: true,
};
export type SettingsValues = typeof defaultSettings;
export type SaveSetting = <K extends keyof SettingsValues>(key: K, value: SettingsValues[K]) => Promise<void>;
type RuntimeInfo = {database: string; config: string; diagnostic: Record<string, unknown>};
type ToolPolicy = {name: string; source: string; enabled: boolean; permission: string};

function SettingRow({label, detail, children}: {label: string; detail: string; children: ReactNode}) {
  return <div className="settings-row">
    <div><strong>{label}</strong><small>{detail}</small></div>
    <div className="settings-control">{children}</div>
  </div>;
}

export function SettingsPage({section, navigate, close, values, save, saved, onSaved, request, project, task,
  providers, openExtensions, openTools, busyTasks, addProvider}: {
  section: SettingsSection; navigate: (section: SettingsSection) => void; close: () => void;
  values: SettingsValues | null; save: SaveSetting; saved: boolean; onSaved: () => void; request: WorkbenchRequest;
  project: string; task: number | null; providers: ReactNode; addProvider: () => void; openExtensions: () => void; openTools: () => void; busyTasks: boolean;
}) {
  const [query, setQuery] = useState('');
  const [working, setWorking] = useState(false);
  const [error, setError] = useState('');
  const [runtime, setRuntime] = useState<RuntimeInfo>();
  const [version, setVersion] = useState('');
  const [policies, setPolicies] = useState<ToolPolicy[]>([]);
  const [expired, setExpired] = useState<number | null>(null);
  const current = values ?? defaultSettings;
  const terms = query.trim().toLowerCase().split(/\s+/).filter(Boolean);
  const searching = terms.length > 0;
  const keys = Object.keys(sections) as SettingsSection[];
  const showing = searching ? keys : [section];

  useEffect(() => {
    if (section !== 'storage' && !searching) return;
    if (runtime) return;
    let live = true;
    Promise.all([request<RuntimeInfo>({op: 'runtime_info'}), getVersion()]).then(([info, currentVersion]) => {
      if (live) {setRuntime(info); setVersion(currentVersion);}
    })
      .catch(reason => {if (live) setError(String(reason));});
    return () => {live = false;};
  }, [section, searching, request, runtime]);

  useEffect(() => {
    if (!project || section !== 'safety' && !searching) return;
    let live = true;
    request<{tools: ToolPolicy[]}>({op: 'tool_catalog', project, task}).then(result => {
      if (live) setPolicies(result.tools);
    }).catch(reason => {if (live) setError(String(reason));});
    return () => {live = false;};
  }, [section, searching, project, task, request]);

  async function run(action: () => Promise<unknown>) {
    setWorking(true);
    setError('');
    try {
      await action();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      setWorking(false);
    }
  }

  function pick<K extends keyof SettingsValues>(key: K, label: string,
    options: {value: string; label: string}[]) {
    return <SelectMenu label={label} value={String(current[key])} options={options} disabled={!values || working}
      onChange={value => void run(() => save(key, (typeof current[key] === 'number' ? Number(value) : value) as SettingsValues[K]))}/>;
  }

  function toggle(key: {[K in keyof SettingsValues]: SettingsValues[K] extends boolean ? K : never}[keyof SettingsValues], label: string) {
    return <input className="settings-switch" type="checkbox" role="switch" aria-label={label} checked={current[key]}
      disabled={!values || working} onChange={event => {
        const checked = event.target.checked;
        void run(() => save(key, checked));
      }}/>;
  }

  function matches(text: string) {
    const haystack = text.toLowerCase();
    return terms.every(term => haystack.includes(term));
  }

  function row(label: string, detail: string, control: ReactNode, tags = '') {
    return matches(`${label} ${detail} ${tags}`) ? <SettingRow key={label} label={label} detail={detail}>{control}</SettingRow> : null;
  }

  const numbers = (values: number[], unit: string) => values.map(value => ({value: String(value), label: `${value}${unit}`}));
  const shortcut = [['命令面板', 'Ctrl/Cmd+K'], ['侧栏', 'Ctrl/Cmd+B'], ['工具详情', 'Ctrl/Cmd+T'],
    ['打开设置', 'Ctrl/Cmd+,'], ['返回或停止', 'Esc']];
  const groups: Record<SettingsSection, ReactNode[]> = {
    general: [
      row('主题', '选择工作台配色', <ThemeSettings onSaved={onSaved}/>, '浅色 暖色 深色'),
      row('紧凑度', '调整对话与侧栏间距', pick('density', '紧凑度', [{value: 'standard', label: '标准'}, {value: 'compact', label: '紧凑'}])),
      row('代码字号', '用于代码和 Diff 预览', pick('code_size', '代码字号', numbers(Array.from({length: 15}, (_, i) => i + 10), ' px'))),
      row('默认权限', '应用于新打开的窗口', pick('window_permission', '默认权限', [
        {value: 'ask', label: '请求批准'}, {value: 'assist', label: '帮我批准'}, {value: 'full', label: '完全访问权限'}])),
      row('自动标题', '使用首条消息生成对话标题', toggle('auto_title', '自动标题')),
      row('后台任务与审批桌面通知', '窗口失焦时提醒', toggle('desktop_notifications', '后台任务与审批桌面通知')),
      row('快捷键', '查看工作台操作', <details><summary>查看</summary><ul>{shortcut.map(([label, key]) =>
        <li key={key}>{label} <kbd>{key}</kbd></li>)}</ul></details>, shortcut.flat().join(' ')),
    ],
    providers: [matches('供应商管理 连接 模型 默认顺序 API Key 凭据 DNS TLS HTTP 代理 计价 单价 币种 Fallback 备用模型 请求重试') &&
      <div key="providers">{providers}</div>],
    safety: [
      row('文件审批', '规则按当前项目生效，默认跟随权限档位', <button className="secondary-button"
        disabled={!project} onClick={openTools}>浏览工具</button>, '自动批准 写入 编辑'),
      ...policies.filter(tool => fileWriteTools.includes(tool.name) || ['run_command', 'run_tests'].includes(tool.name)
        || tool.source.startsWith('MCP/')).map(tool => {
        const external = tool.source.startsWith('MCP/');
        const options = [{value: '', label: '默认'}, {value: external ? 'allow' : 'ask', label: '每次询问'},
          ...(fileWriteTools.includes(tool.name) ? [{value: 'assist', label: '自动批准工作区内修改'}] : []),
          {value: 'deny', label: '拒绝'}, {value: 'disabled', label: '全局禁用'}];
        return row(tool.name, `${tool.source} · 当前项目规则`, <SelectMenu label={tool.name}
          value={tool.enabled ? tool.permission : 'disabled'} options={options} disabled={working}
          onChange={permission => void run(async () => {
            const args = {op: 'tool_setting', project, task, name: tool.name};
            if (permission === 'disabled') await request({...args, enabled: false});
            else {
              await request({...args, permission});
              if (!tool.enabled) await request({...args, enabled: true});
            }
            const result = await request<{tools: ToolPolicy[]}>({op: 'tool_catalog', project, task});
            setPolicies(result.tools);
            onSaved();
          })}/>, '文件 Shell 命令 工具 禁止列表 外部权限');
      }),
      row('Diff 基线', '为新任务记录工作区变更基线', toggle('diff_baseline', 'Diff 基线')),
      row('代码快照', '为后续轮次保留代码回滚点', toggle('snapshots', '代码快照')),
      row('快照保留', '用于手动清理过期快照', pick('snapshot_days', '快照保留',
        [{value: '0', label: '永久保留'}, ...numbers([7, 30, 90], ' 天')])),
      row('清理快照', expired === null ? '预览可清理的快照' : `${expired} 个快照超过保留期限`,
        <div className="settings-actions"><button className="secondary-button" disabled={!current.snapshot_days || working || busyTasks}
          onClick={() => void run(async () => {
            const result = await request<{count: number}>({op: 'snapshot_cleanup', confirm: false});
            setExpired(result.count);
          })}>预览</button>
          {expired !== null && expired > 0 && <button className="secondary-button" disabled={working || busyTasks}
            onClick={() => void run(async () => {
              await request({op: 'snapshot_cleanup', confirm: true});
              setExpired(null);
            })}>确认删除</button>}</div>, '保留 回滚'),
    ],
    context: [
      row('摘要阈值', '达到上下文比例后触发压缩', pick('compact_percent', '摘要阈值',
        numbers([...new Set([50, 60, 70, 75, 80, 85, 90, 95, current.compact_percent])].sort((a, b) => a - b), '%'))),
      row('项目规则', '读取项目中的 AGENTS.md', toggle('project_rules', '项目规则')),
      row('项目记忆', '为任务检索相关项目记忆', toggle('project_memory', '项目记忆')),
      matches('联网搜索 SearXNG 地址 连接测试 web_search') &&
        <WorkbenchPreferences key="search" page="search" task={null} request={request} onSaved={onSaved}/>,
    ],
    automation: [
      row('自动技能', '自动匹配 Skill，支持手动调用', toggle('skills_auto', '自动技能')),
      row('MCP 工具', '在新任务中启用已配置的 MCP 工具', toggle('mcp_enabled', 'MCP 工具')),
      row('子代理', '在新任务中启用已配置的子代理', toggle('agents_enabled', '子代理')),
      row('扩展管理', '管理 Skill、MCP 与子代理', <button className="secondary-button" onClick={openExtensions}>打开</button>),
      row('定时任务', '应用运行时自动执行到期 Cron', toggle('cron_enabled', '定时任务')),
      matches('任务提醒 会话费用 模型请求轮次 预警 预算 上限 单任务 单会话 币种') &&
        <WorkbenchPreferences key="budget" page="budget" task={task} request={request} onSaved={onSaved}/>,
    ],
    storage: [
      ...(['database', 'config'] as const).map(kind => row(kind === 'database' ? '数据库' : '配置目录',
        runtime?.[kind] ?? '读取中…', <button className="secondary-button" disabled={!runtime || working}
          onClick={() => void run(() => request({op: 'open_storage', kind}))}>打开目录</button>, 'SQLite .harness 路径')),
      row('版本', 'LianCode 桌面端', <span>{version || '读取中…'}</span>),
      row('诊断导出', '包含版本与本地服务状态', <button className="secondary-button" disabled={!runtime || working}
        onClick={() => void run(() => invoke('save_diagnostics', {
          contents: JSON.stringify({version, ...runtime?.diagnostic}, null, 2),
        }))}>导出</button>, '日志'),
    ],
  };
  const results = showing.filter(id => groups[id].some(Boolean));

  return <div className="settings-page">
    <aside className="settings-sidebar" aria-label="设置导航">
      <button className="secondary-button settings-back" aria-keyshortcuts="Escape" onClick={close}><ArrowLeft size={16}/> 返回工作台</button>
      <label className="settings-search"><Search size={15}/><input autoFocus aria-label="搜索设置" placeholder="搜索设置"
        value={query} onChange={event => setQuery(event.target.value)}/></label>
      <nav>{keys.map(id => {
        const [label, Icon] = sections[id];
        return <button key={id} type="button" aria-current={!terms.length && id === section ? 'page' : undefined}
          onClick={() => {navigate(id); setQuery(''); setError('');}}><Icon size={16}/>{label}</button>;
      })}</nav>
    </aside>
    <main className="settings-content" aria-label="设置">
      <div className="settings-content-inner">
        <header className="settings-heading"><h1>{terms.length ? '搜索结果' : sections[section][0]}</h1>
          <div className="settings-heading-actions">
            <span className="settings-saved" role="status">{saved && <><Check size={14}/> 已保存</>}</span>
            {!terms.length && section === 'providers' && <button type="button" className="primary-button" onClick={addProvider}>＋ 添加供应商</button>}
          </div></header>
        {error && <p className="feedback" role="alert">{error}</p>}
        {!results.length && <p className="muted">没有匹配的设置</p>}
        {results.map(id => <section className="settings-group" key={id} aria-label={sections[id][0]}>
          {terms.length > 0 && <h2>{sections[id][0]}</h2>}
          {groups[id]}
        </section>)}
      </div>
    </main>
  </div>;
}

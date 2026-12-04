import {SelectMenu} from './overlays';
import {EditValue, Help} from './compact-controls';
import {useEffect, useState} from 'react';
import type {WorkbenchRequest} from './onboarding';
import type {TaskBudget} from './session';

type SearchSettings = {configured: string; effective: string};
const emptyBudget: TaskBudget = {cost: '', currency: 'CNY', rounds: 0};

export function WorkbenchPreferences({page, task, request, onSaved}: {
  page: 'search' | 'budget'; task: number | null; request: WorkbenchRequest; onSaved: () => void;
}) {
  const [endpoint, setEndpoint] = useState('');
  const [effective, setEffective] = useState('');
  const [defaults, setDefaults] = useState<TaskBudget>(emptyBudget);
  const [runDefaults, setRunDefaults] = useState<TaskBudget>(emptyBudget);
  const [override, setOverride] = useState<TaskBudget | null>(null);
  const [scope, setScope] = useState(task === null ? 'defaults' : 'task');
  const [ready, setReady] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const budget = scope === 'run' ? runDefaults : scope === 'task' ? override ?? defaults : defaults;

  useEffect(() => {
    let mounted = true;
    async function load() {
      try {
        if (page === 'search') {
          const saved = await request<SearchSettings>({op: 'search_get'});
          if (!mounted) return;
          setEndpoint(saved.configured);
          setEffective(saved.effective);
        } else {
          const saved = await request<{defaults: TaskBudget; override: TaskBudget | null; run_defaults: TaskBudget}>({op: 'budget_get', task});
          if (!mounted) return;
          setDefaults(saved.defaults);
          setRunDefaults(saved.run_defaults);
          setOverride(saved.override);
        }
        setReady(true);
      } catch (error) {
        if (mounted) setMessage(error instanceof Error ? error.message : String(error));
      }
    }
    void load();
    return () => {mounted = false;};
  }, [page, request, task]);

  function change(fields: Partial<TaskBudget>) {
    if (scope === 'task') setOverride({...budget, ...fields});
    else if (scope === 'run') setRunDefaults({...budget, ...fields});
    else setDefaults({...budget, ...fields});
  }

  async function save(test = false, reset = false) {
    setBusy(true);
    setMessage('');
    try {
      if (page === 'search') {
        if (test) {
          const result = await request<{error: string | null; count: number}>({op: 'search_test', endpoint});
          setMessage(result.error ?? (result.count ? '搜索连接成功。' : '连接正常，测试关键词暂无结果。'));
        } else {
          const result = await request<SearchSettings>({op: 'search_save', endpoint});
          setEndpoint(result.configured);
          setEffective(result.effective);
          onSaved();
        }
      } else {
        const result = await request<{budget: TaskBudget}>({
          op: 'budget_save', task: scope === 'task' ? task : null, scope: scope === 'run' ? 'run' : 'session',
          budget: reset ? null : budget,
        });
        if (scope === 'task') setOverride(reset ? null : result.budget);
        else if (scope === 'run') setRunDefaults(result.budget);
        else setDefaults(result.budget);
        onSaved();
      }
    } catch (error) {
      setMessage(error instanceof Error ? error.message : String(error));
    } finally {
      setBusy(false);
    }
  }

  return <form className="settings-card connection-form" aria-label={page === 'search' ? '联网搜索' : '任务提醒'}
    onSubmit={event => {event.preventDefault(); void save();}}>
    <h2>{page === 'search' ? '联网搜索' : '任务提醒'}</h2>
    <fieldset disabled={!ready || busy}>
      {page === 'search' ? <>
        <EditValue label="SearXNG 地址" value={endpoint || effective}><input type="url" value={endpoint} placeholder="http://127.0.0.1:8080"
          onChange={event => setEndpoint(event.target.value)}/></EditValue>
        <Help label="搜索配置说明">启用 SearXNG 的 JSON 输出。留空时读取 LIANCODE_SEARXNG_URL。
          {effective && <p>当前使用 <code>{effective}</code></p>}</Help>
      </> : <>
        <div className="select-field">适用范围<SelectMenu label="适用范围" value={scope}
          options={[{value: 'defaults', label: '所有会话的默认提醒'}, {value: 'run', label: '每次 Agent 任务'},
            ...(task === null ? [] : [{value: 'task', label: '当前会话'}])]}
          onChange={setScope}/></div>
        <EditValue label="累计费用" value={budget.cost ? `${budget.cost} ${budget.currency}` : '关闭'}><input inputMode="decimal" placeholder="留空关闭" value={budget.cost}
          onChange={event => change({cost: event.target.value})}/></EditValue>
        <EditValue label="币种" value={budget.currency}><input required value={budget.currency} maxLength={3} placeholder="CNY"
          onChange={event => change({currency: event.target.value.toUpperCase()})}/></EditValue>
        <EditValue label="请求轮次" value={budget.rounds || '关闭'}><input type="number" min="0" max="100000" step="1" required value={budget.rounds}
          onChange={event => change({rounds: event.target.valueAsNumber})}/></EditValue>
        <Help label="阈值说明">轮次填 0 或费用留空可关闭提醒。达到阈值后任务继续运行。</Help>
      </>}
    </fieldset>
    {message && <p className="feedback" role="status">{message}</p>}
    <footer className="modal-actions">
      {page === 'search' && <button type="button" className="secondary-button" disabled={!ready || busy}
        onClick={() => void save(true)}>连接测试</button>}
      {page === 'budget' && scope === 'task' && override && <button type="button" className="secondary-button"
        disabled={!ready || busy} onClick={() => void save(false, true)}>使用默认提醒</button>}
      <button className="primary-button" disabled={!ready || busy}>{busy ? '处理中…' : '保存'}</button>
    </footer>
  </form>;
}

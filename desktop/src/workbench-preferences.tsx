import {useEffect, useState} from 'react';
import {X} from 'lucide-react';
import type {WorkbenchRequest} from './onboarding';
import type {TaskBudget} from './session';

type SearchSettings = {configured: string; effective: string};
const emptyBudget: TaskBudget = {cost: '', currency: 'CNY', rounds: 0};

export function WorkbenchPreferences({page, task, request, close}: {
  page: 'search' | 'budget'; task: number | null; request: WorkbenchRequest; close: () => void;
}) {
  const [endpoint, setEndpoint] = useState('');
  const [effective, setEffective] = useState('');
  const [defaults, setDefaults] = useState<TaskBudget>(emptyBudget);
  const [override, setOverride] = useState<TaskBudget | null>(null);
  const [scope, setScope] = useState(task === null ? 'defaults' : 'task');
  const [ready, setReady] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const budget = scope === 'task' ? override ?? defaults : defaults;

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
          const saved = await request<{defaults: TaskBudget; override: TaskBudget | null}>({op: 'budget_get', task});
          if (!mounted) return;
          setDefaults(saved.defaults);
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
          setMessage('搜索设置已保存。');
        }
      } else {
        const result = await request<{budget: TaskBudget}>({
          op: 'budget_save', task: scope === 'task' ? task : null, budget: reset ? null : budget,
        });
        if (scope === 'task') setOverride(reset ? null : result.budget);
        else setDefaults(result.budget);
        setMessage(reset ? '已恢复默认提醒。' : '提醒设置已保存。');
      }
    } catch (error) {
      setMessage(error instanceof Error ? error.message : String(error));
    } finally {
      setBusy(false);
    }
  }

  return <div className="modal-backdrop"><form className="modal connection-form" role="dialog"
    aria-modal="true" aria-labelledby="preferences-title" onSubmit={event => {event.preventDefault(); void save();}}>
    <header className="modal-header"><h2 id="preferences-title">{page === 'search' ? '联网搜索' : '任务提醒'}</h2>
      <button type="button" className="icon-button" aria-label="关闭设置" onClick={close}><X size={18}/></button></header>
    <fieldset disabled={!ready || busy}>
      {page === 'search' ? <>
        <label>SearXNG 地址<input type="url" value={endpoint} placeholder="http://127.0.0.1:8080"
          onChange={event => setEndpoint(event.target.value)}/></label>
        <p className="muted">请在服务端启用 JSON 输出。留空时读取 LIANCODE_SEARXNG_URL。</p>
        {effective && <p className="muted">当前使用 <code>{effective}</code></p>}
      </> : <>
        <label>适用范围<select value={scope} onChange={event => setScope(event.target.value)}>
          <option value="defaults">所有会话的默认提醒</option>
          {task !== null && <option value="task">当前会话</option>}
        </select></label>
        <label>累计费用提醒<input inputMode="decimal" placeholder="留空关闭" value={budget.cost}
          onChange={event => change({cost: event.target.value})}/></label>
        <label>币种<input required value={budget.currency} maxLength={3} placeholder="CNY"
          onChange={event => change({currency: event.target.value.toUpperCase()})}/></label>
        <label>主 Agent 请求轮次提醒<input type="number" min="0" max="100000" step="1" required value={budget.rounds}
          onChange={event => change({rounds: event.target.valueAsNumber})}/></label>
        <p className="muted">0 表示关闭轮次提醒。达到设定值时在输入区提示，任务可继续运行。</p>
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
  </form></div>;
}

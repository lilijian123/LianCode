import { useState } from 'react';
import type { FormEvent } from 'react';
import { Braces, Check, CircleAlert, Plus, X } from 'lucide-react';
import { ExecutionActivity, FileReview } from './activity';
import type { Model, SessionEvent } from './session';
import type { conversationMetrics } from './conversation-metrics';
import { ThemeSettings } from './theme';

export { toolStatus } from './activity';

export type Pane = 'review' | 'activity' | 'usage';

const labels: Record<Pane, string> = {review: '审阅', activity: '活动', usage: '用量'};

export function Inspector({pane, onPane, events, metrics, close}: {
  pane: Pane; onPane: (value: Pane) => void; events: SessionEvent[];
  metrics: ReturnType<typeof conversationMetrics>; close: () => void;
}) {
  const usage = events.filter(event => event.kind === 'usage').map(event =>
    event.data as Partial<Record<'prompt_tokens' | 'completion_tokens' | 'total_tokens', number | null>>
      & {cost?: string; currency?: string});
  const fees = new Map<string, number>();
  for (const row of usage) {
    if (row.cost && row.currency) fees.set(row.currency, (fees.get(row.currency) ?? 0) + Number(row.cost));
  }

  return <aside className="inspector" aria-label="对话详情">
    <header className="inspector-header">
      <div className="pane-tabs" aria-label="详情视图">
        {(Object.keys(labels) as Pane[]).map(tab =>
          <button key={tab} className={tab === pane ? 'selected' : ''} onClick={() => onPane(tab)} aria-pressed={tab === pane}>{labels[tab]}</button>)}
      </div>
      <button className="icon-button" aria-label="关闭详情" title="关闭详情" onClick={close}><X size={17}/></button>
    </header>
    <div className="inspector-body">
      {pane === 'review' && <FileReview events={events}/>}
      {pane === 'activity' && <ExecutionActivity events={events}/>}
      {pane === 'usage' && <>
        <h2><Braces size={16}/> 最近一次模型请求</h2>
        <dl className="usage-list context-usage">
          <div><dt>上下文输入 / 窗口</dt><dd>{metrics.input === null ? '未报告' :
            `${metrics.estimated ? '约 ' : ''}${metrics.input.toLocaleString('zh-CN')} / ${metrics.limit?.toLocaleString('zh-CN') ?? '—'}`}</dd></div>
          <div><dt>缓存命中 Token</dt><dd>{metrics.cache === null ? '未报告' : `${metrics.cached?.toLocaleString('zh-CN')}（${metrics.cache.toFixed(1)}%）`}</dd></div>
        </dl>
        <h2><Braces size={16}/> 模型用量</h2>
        <dl className="usage-list">
          {([['输入 Token', 'prompt_tokens'], ['输出 Token', 'completion_tokens'], ['合计 Token', 'total_tokens']] as const)
            .map(([label, key]) => {
              const known = usage.map(row => row[key]).filter(value => typeof value === 'number');
              return <div key={key}><dt>{label}</dt>
                <dd>{known.length ? known.reduce((sum, count) => sum + count, 0).toLocaleString('zh-CN')
                  + (known.length < usage.length ? '（部分）' : '') : '未报告'}</dd></div>;
            })}
          <div><dt>估算费用</dt><dd>
            {fees.size ? [...fees].map(([currency, total]) =>
              `${total.toLocaleString('zh-CN', {maximumFractionDigits: 8})} ${currency}`).join(' / ')
              + (usage.some(row => !row.cost) ? '（部分）' : '') : '无法估算'}
          </dd></div>
        </dl>
      </>}
    </div>
  </aside>;
}

const blankModel = {name: '', endpoint: '', model: ''};

export function ModelSettings({models, fallbackModels, current, save, test, close}: {
  models: Model[];
  fallbackModels: Model[];
  current: string;
  save: (config: Model, secret: string, clear: boolean) => Promise<void>;
  test: (config: Model, secret: string, clear: boolean) => Promise<string>;
  close: () => void;
}) {
  const [config, setConfig] = useState<Model>(() => models.find(model => model.name === current) ?? blankModel);
  const [secret, setSecret] = useState('');
  const [clear, setClear] = useState(false);
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState('');
  const editing = models.some(model => model.name === config.name);
  function select(model: Model) {
    setConfig(model);
    setSecret('');
    setClear(false);
    setFeedback('');
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const testing = ((event.nativeEvent as SubmitEvent).submitter as HTMLButtonElement | null)?.value === 'test';
    setBusy(true);
    setFeedback('');
    const trimmed = {...config, name: config.name.trim(), endpoint: config.endpoint.trim(), model: config.model.trim()};
    try {
      if (testing) setFeedback(await test(trimmed, secret, clear));
      else await save(trimmed, secret, clear);
    } catch (error) {
      setFeedback(error instanceof Error ? error.message : String(error));
    } finally {
      setBusy(false);
    }
  }

  return <div className="modal-backdrop" onMouseDown={event => {if (event.target === event.currentTarget && !busy) close();}}>
    <section className="modal" role="dialog" aria-modal="true" aria-labelledby="model-settings-title">
      <header className="modal-header">
        <div><h2 id="model-settings-title">设置</h2></div>
        <button type="button" className="icon-button" aria-label="关闭模型设置" onClick={close} disabled={busy}><X size={19}/></button>
      </header>
      <ThemeSettings/>
      <h3 className="settings-section-title">模型连接</h3>
      <div className="model-list">
        {models.map(model => <button key={model.name} type="button" className={model.name === config.name ? 'selected' : ''} disabled={busy} onClick={() => select(model)}>{model.name}</button>)}
        <button type="button" onClick={() => select(blankModel)} disabled={busy}><Plus size={14}/> 新建连接</button>
      </div>
      <form onSubmit={submit} className="connection-form">
        <fieldset disabled={busy}>
          <label>连接名称<input autoFocus required placeholder="我的模型" value={config.name}
            onChange={event => setConfig({...config, name: event.target.value})}/></label>
          <label>API 地址<input required type="url" placeholder="https://api.example.com/v1" value={config.endpoint}
            onChange={event => setConfig({...config, endpoint: event.target.value})}/></label>
          <label>模型 ID<input required placeholder="服务提供商的模型名称" value={config.model}
            onChange={event => setConfig({...config, model: event.target.value})}/></label>
          <label>API 密钥<input type="password" autoComplete="off" placeholder={editing ? '留空保留已保存的密钥' : '可选'}
            value={secret} disabled={clear} onChange={event => setSecret(event.target.value)}/></label>
          {editing && <label className="checkbox-field"><input type="checkbox" checked={clear} onChange={event => {
            setClear(event.target.checked);
            if (event.target.checked) setSecret('');
          }}/>清除已保存的密钥</label>}
          <details className="advanced">
            <summary>高级设置</summary>
            <div>
              <label>上下文长度<input type="number" min="1" step="1" value={config.context_tokens ?? 32768}
                onChange={event => setConfig({...config, context_tokens: event.target.valueAsNumber})}/></label>
              <label>最大轮次<input type="number" min="1" step="1" value={config.max_rounds ?? 12}
                onChange={event => setConfig({...config, max_rounds: event.target.valueAsNumber})}/></label>
              <label>模型请求重试次数<input type="number" required min="0" max="5" step="1" value={config.retries ?? 1}
                onChange={event => setConfig({...config, retries: event.target.valueAsNumber})}/></label>
              <label>备用模型<select value={config.fallback ?? ''}
                onChange={event => setConfig({...config, fallback: event.target.value})}>
                <option value="">关闭自动切换</option>
                {fallbackModels.filter(item => item.name !== config.name).map(item =>
                  <option key={item.name} value={item.name}>{item.model} · {item.endpoint}</option>)}
              </select></label>
              <label>输入单价<input inputMode="decimal" value={config.input_price ?? ''}
                onChange={event => setConfig({...config, input_price: event.target.value})}/></label>
              <label>输出单价<input inputMode="decimal" value={config.output_price ?? ''}
                onChange={event => setConfig({...config, output_price: event.target.value})}/></label>
              <label>币种<input placeholder="CNY 或 USD" value={config.currency ?? ''}
                onChange={event => setConfig({...config, currency: event.target.value})}/></label>
              <label>每单价的 Token 数<input type="number" min="1" step="1" value={config.units ?? 1000000}
                onChange={event => setConfig({...config, units: event.target.valueAsNumber})}/></label>
            </div>
          </details>
        </fieldset>
        {feedback && <div className="feedback" role="status">{feedback === '连接成功' ? <Check size={16}/> : <CircleAlert size={16}/>}{feedback}</div>}
        <footer className="modal-actions">
          <button type="submit" value="test" className="secondary-button" disabled={busy}>测试连接</button>
          <button type="submit" value="save" className="primary-button" disabled={busy}>{busy ? '处理中…' : '保存连接'}</button>
        </footer>
      </form>
    </section>
  </div>;
}

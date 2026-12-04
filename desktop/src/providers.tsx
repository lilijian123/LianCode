import {Popover, SelectMenu} from './overlays';
import {EditAction, EditValue, Help} from './compact-controls';
import {useEffect, useRef, useState} from 'react';
import {ArrowDown, ArrowUp, Check, Cloud, Eye, EyeOff, GripVertical, Pencil, Plus, Radio, Server, X} from 'lucide-react';
import {mergeModels, moveModel, providerPresets} from './provider-data';
import type {Provider, ProviderModel} from './provider-data';
import {ThemeSettings} from './theme';
import {CapabilitySettings, ModelMetadata, PricingChoice} from './model-metadata';
import './providers.css';

type Request = <T extends object = object>(data: Record<string, unknown>) => Promise<{ok: true} & T>;
export type Diagnostic = {dns_ms: number | null; tls_ms: number | null; http_status: number | null; error: string | null; model?: string};
export const diagnosticHints: Record<string, string> = {
  InvalidCredentials: '凭据校验失败。请检查 API Key 和模型访问权限。',
  InvalidModelResponse: '接口已响应，但未返回兼容的模型回复。请检查 API 协议和端点。',
  'HTTP 404': '未找到接口或模型。请检查端点、协议和模型 ID。',
  'HTTP 429': '请求被限流。请检查配额或稍后重试。',
  ENOTFOUND: 'DNS 解析失败。请检查端点域名或代理地址。',
  ConnectionRefused: '连接被拒绝。请检查服务或代理是否运行。',
  TLSHandshakeFailed: 'TLS 握手失败。请检查端点证书和代理配置。',
  Timeout: '连接超时。请检查网络和代理配置。',
};
const blank = (): Provider => ({
  id: crypto.randomUUID(), name: '', preset: '', endpoint: '', protocol: 'openai', network_mode: 'system', proxy_url: '', models: [],
});

export function ProviderSettings({request, close, refresh, running, legacy, fallbackModels, openPreferences}: {
  request: Request; close: () => void; refresh: () => Promise<void>; running: boolean; legacy: () => void;
  fallbackModels: {name: string; model: string; endpoint: string}[];
  openPreferences: (page: 'search' | 'budget') => void;
}) {
  const [providers, setProviders] = useState<Provider[]>([]);
  const [active, setActive] = useState<string | null>(null);
  const [draft, setDraft] = useState<Provider | null>(null);
  const [secret, setSecret] = useState('');
  const [visible, setVisible] = useState(false);
  const [catalog, setCatalog] = useState<ProviderModel[] | null>(null);
  const [selected, setSelected] = useState<string[]>([]);
  const [manual, setManual] = useState('');
  const [dragging, setDragging] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState('');
  const [diagnostic, setDiagnostic] = useState<Diagnostic | null>(null);
  const [testModel, setTestModel] = useState('');
  const discoverTrigger = useRef<HTMLButtonElement>(null);
  const original = providers.find(item => item.id === draft?.id);
  const selectedModel = draft?.models.find(item => item.id === testModel) ?? draft?.models[0];

  function showError(error: unknown) {
    setFeedback(error instanceof Error ? error.message : String(error));
  }

  useEffect(() => {
    let mounted = true;
    request<{providers: Provider[]; active: string | null}>({op: 'provider_list'}).then(result => {
      if (mounted) {
        setProviders(result.providers);
        setActive(result.active);
      }
    }).catch(error => {if (mounted) showError(error);});
    return () => {mounted = false;};
  }, [request]);

  function edit(provider: Provider) {
    setDraft({...provider});
    setSecret('');
    setVisible(false);
    setManual('');
    setCatalog(null);
    setDiagnostic(null);
    setTestModel('');
    setFeedback('');
  }

  async function operate(op: string, id?: string) {
    if (busy) return;
    if (op !== 'provider_activate' && (!draft || !draft.endpoint.trim() ||
      (!secret.trim() && (!original?.has_secret || original.endpoint !== draft.endpoint.trim())))) {
      setFeedback('请填写端点地址与 API Key');
      return;
    }
    setBusy(true);
    setDiagnostic(null);
    setFeedback('');
    try {
      const args = draft ? {provider: {...draft, endpoint: draft.endpoint.trim(), name: draft.name.trim()}, secret: secret.trim()} : {};
      if (op === 'provider_discover') {
        const {models} = await request<{models: ProviderModel[]}>({op, ...args});
        setSelected(draft!.models.map(model => model.id));
        setCatalog(models);
      } else if (op === 'provider_test') {
        const result = await request<{diagnostic: Diagnostic}>({op, ...args, ...(selectedModel && {model: selectedModel.id})});
        setDiagnostic(result.diagnostic);
      } else if (op === 'provider_save') {
        const result = await request<{provider: Provider; active: string | null; active_sessions?: boolean}>({op, ...args});
        setProviders(previous => previous.some(item => item.id === result.provider.id)
          ? previous.map(item => item.id === result.provider.id ? result.provider : item) : [...previous, result.provider]);
        setActive(result.active);
        setDraft(null);
        setSecret('');
        setVisible(false);
        await refresh();
        setFeedback(running || result.active_sessions ? '配置已保存，新会话生效' : '配置已保存');
      } else {
        const result = await request<{active: string; active_sessions?: boolean}>({op, id});
        setActive(result.active);
        await refresh();
        setFeedback(running || result.active_sessions ? '默认供应商已设置，新会话生效' : '默认供应商已设置');
      }
    } catch (error) {
      showError(error);
    } finally {
      setBusy(false);
    }
  }

  function reorder(from: number, to: number) {
    if (draft && to >= 0 && to < draft.models.length && from !== to) {
      setDraft({...draft, models: moveModel(draft.models, from, to)});
    }
    setDragging(null);
  }

  function addManual() {
    if (!draft || !manual.trim()) return;
    setDraft({...draft, models: mergeModels(draft.models,
      [{id: manual.trim(), context_tokens: null, max_output_tokens: null}])});
    setManual('');
  }

  return <div className="modal-backdrop" onMouseDown={event => {if (event.target === event.currentTarget && !busy) close();}}>
    <section className="modal providers-modal" role="dialog" aria-modal="true" aria-labelledby="providers-title">
      <header className="modal-header">
        <div><h2 id="providers-title">模型供应商</h2></div>
        <button className="icon-button" onClick={close} aria-label="关闭设置" disabled={busy}><X size={19}/></button>
      </header>
      <ThemeSettings/>
      {!draft ? <>
        <div className="providers-toolbar">
          <button className="secondary-button" onClick={legacy}>旧模型连接</button>
          <button className="secondary-button" onClick={() => openPreferences('search')}>联网搜索</button>
          <button className="secondary-button" onClick={() => openPreferences('budget')}>任务提醒</button>
          <button className="primary-button" onClick={() => edit(blank())}><Plus size={16}/> 添加供应商</button>
        </div>
        <div className="provider-list">
          {providers.map(item => <article className="provider-card" key={item.id}>
            <span className="provider-mark" aria-hidden="true">{item.preset ? item.name.slice(0, 2).toUpperCase() : <Server size={18}/>}</span>
            <div className="provider-identity">
              <strong>{item.name}</strong>
              <small title={item.endpoint}>{item.models[0]?.id || item.endpoint}</small>
              {item.models[0] && <ModelMetadata model={item.models[0]}/>}
            </div>
            <span className="provider-state" data-active={active === item.id}>{active === item.id ? <Radio size={14}/> : <Cloud size={14}/>}
              {active === item.id ? '当前激活' : '未激活'}
            </span>
            <div className="provider-card-actions">
              <button className="icon-button" title="编辑" aria-label={`编辑 ${item.name}`} onClick={() => edit(item)}><Pencil size={15}/></button>
              {active !== item.id && <button className="secondary-button" disabled={busy}
                onClick={() => void operate('provider_activate', item.id)}>设为默认</button>}
            </div>
          </article>)}
          {!providers.length && <p className="provider-empty muted">暂无供应商</p>}
        </div>
      </> : <form className="connection-form provider-form" onSubmit={event => {
        event.preventDefault();
        void operate('provider_save');
      }}>
        <fieldset disabled={busy}>
          <div className="provider-field-grid">
            <div className="select-field">厂商预设<SelectMenu label="厂商预设" value={draft.preset}
              options={[{value: '', label: '自定义'}, ...providerPresets.map(item => ({value: item.preset, label: item.name,
                detail: item.protocol === 'anthropic' ? 'Claude 兼容' : 'OpenAI 兼容'}))]}
              onChange={value => {
                const preset = providerPresets.find(item => item.preset === value);
                setDraft(preset ? {...draft, ...preset, models: [], proxy_url: ''} : {...draft, preset: ''});
                setDiagnostic(null);
              }}/></div>
            <EditValue label="名称" value={draft.name} required><input required value={draft.name} onChange={event => setDraft({...draft, name: event.target.value})}/></EditValue>
          </div>
          <EditValue label="端点" value={draft.endpoint} required><input required type="url" value={draft.endpoint} placeholder="https://api.example.com/v1"
            onChange={event => {setDraft({...draft, endpoint: event.target.value}); setDiagnostic(null);}}/>
          </EditValue>
          <EditValue key={String(Boolean(original?.has_secret && original.endpoint === draft.endpoint.trim()))} label="API Key"
            value={original?.has_secret && original.endpoint === draft.endpoint.trim() ? '••••••••' : undefined} required>
            <span className="provider-secret">
            <input required={!original?.has_secret || original?.endpoint !== draft.endpoint.trim()}
              type={visible ? 'text' : 'password'} autoComplete="off" value={secret}
              placeholder={original?.has_secret ? '留空保留已保存的密钥' : '输入供应商 API Key'}
              onChange={event => {setSecret(event.target.value); setDiagnostic(null);}}/>
            <button type="button" className="icon-button" aria-label={visible ? '隐藏 API Key' : '显示 API Key'} onClick={() => setVisible(!visible)}>
              {visible ? <EyeOff size={17}/> : <Eye size={17}/>}
            </button>
          </span></EditValue>
          <div className="provider-model-heading"><strong>模型列表</strong>
            <button ref={discoverTrigger} type="button" className="secondary-button" aria-expanded={catalog !== null}
              onClick={() => catalog ? setCatalog(null) : void operate('provider_discover')}>拉取模型</button>
          </div>
          {catalog && <Popover anchor={discoverTrigger} keepOpen={discoverTrigger} alignEnd close={restore => {
            setCatalog(null);
            if (restore) discoverTrigger.current?.focus();
          }}><section className="provider-catalog" aria-label="选择可用模型">
            <header><strong>选择可用模型</strong><button type="button" className="icon-button" aria-label="关闭模型选择" onClick={() => setCatalog(null)}><X size={16}/></button></header>
            <div className="provider-catalog-list" onKeyDown={event => {
              if (event.key !== 'ArrowUp' && event.key !== 'ArrowDown') return;
              const options = [...event.currentTarget.querySelectorAll('input')];
              const index = options.indexOf(event.target as HTMLInputElement);
              if (index < 0) return;
              event.preventDefault();
              options[(index + (event.key === 'ArrowDown' ? 1 : options.length - 1)) % options.length]?.focus();
            }}>
              {catalog.map((item, index) => <label key={item.id} className="checkbox-field">
                <input type="checkbox" autoFocus={index === 0} checked={selected.includes(item.id)} onChange={event =>
                  setSelected(event.currentTarget.checked ? [...selected, item.id] : selected.filter(id => id !== item.id))}/>
                <span>{item.id}</span>{item.context_tokens !== null && <small>{item.context_tokens.toLocaleString()} 上下文</small>}
              </label>)}
              {!catalog.length && <p className="muted">供应商没有返回模型。</p>}
            </div>
            <button className="primary-button" type="button" onClick={() => {
              setDraft({...draft, models: mergeModels(draft.models, catalog.filter(item => selected.includes(item.id)))});
              setCatalog(null);
            }}>添加选中模型</button>
          </section></Popover>}
          <ol className="provider-models">
            {draft.models.map((item, index) => <li key={item.id} draggable onDragStart={event => {
              setDragging(index);
              event.dataTransfer.setData('text/plain', item.id);
              event.dataTransfer.effectAllowed = 'move';
            }} onDragEnd={() => setDragging(null)} onDragOver={event => event.preventDefault()} onDrop={event => {
              event.preventDefault();
              if (dragging !== null) reorder(dragging, index);
            }}>
              <GripVertical size={15} className="provider-grip"/><code>{item.id}</code>
              {index === 0 && <small className="provider-default">默认</small>}
              <ModelMetadata model={item}/>
              <button type="button" className="icon-button" aria-label={`上移 ${item.id}`} disabled={index === 0} onClick={() => reorder(index, index - 1)}><ArrowUp size={14}/></button>
              <button type="button" className="icon-button" aria-label={`下移 ${item.id}`} disabled={index === draft.models.length - 1} onClick={() => reorder(index, index + 1)}><ArrowDown size={14}/></button>
              <button type="button" className="icon-button" aria-label={`移除 ${item.id}`} onClick={() => setDraft({...draft, models: draft.models.filter(model => model.id !== item.id)})}><X size={14}/></button>
            </li>)}
          </ol>
          <EditAction label="手动添加"><div className="provider-manual">
            <input aria-label="手动输入模型 ID" placeholder="手动输入模型 ID" value={manual} onChange={event => setManual(event.target.value)}
              onKeyDown={event => {if (event.key === 'Enter' && manual.trim()) {event.preventDefault(); addManual();}}}/>
            <button type="button" className="secondary-button" disabled={!manual.trim()} onClick={addManual}>添加</button>
          </div></EditAction>
          {selectedModel && <>
            <div className="provider-field-grid">
              <div className="select-field">测试与配置模型<SelectMenu label="测试与配置模型" value={selectedModel.id}
                options={draft.models.map(item => ({value: item.id, label: item.id}))}
                onChange={value => {setTestModel(value); setDiagnostic(null);}}/></div>
            </div>
            <details className="advanced" key={selectedModel.id}>
              <summary>模型能力</summary>
              <div>
                <CapabilitySettings model={selectedModel} change={fields =>
                  setDraft({...draft, models: draft.models.map(item => item.id === selectedModel.id ? {...item, ...fields} : item)})}/>
                <label>上下文上限<input type="number" min="1" step="1" placeholder="默认 32768" value={selectedModel.context_tokens ?? ''}
                  onChange={event => {
                    const value = event.target.valueAsNumber;
                    setDraft({...draft, models: draft.models.map(item => item.id === selectedModel.id
                      ? {...item, context_tokens: Number.isNaN(value) ? null : value} : item)});
                  }}/></label>
                <label>模型请求重试次数<input required type="number" min="0" max="5" step="1" value={selectedModel.retries ?? 1}
                  onChange={event => setDraft({...draft, models: draft.models.map(item =>
                    item.id === selectedModel.id ? {...item, retries: event.target.valueAsNumber} : item)})}/></label>
                <div className="select-field">备用模型<SelectMenu label="备用模型" value={selectedModel.fallback ?? ''}
                  options={[{value: '', label: '关闭自动切换'},
                    ...draft.models.filter(item => item.id !== selectedModel.id).map(item =>
                      ({value: `provider:${draft.id}:${item.id}`, label: item.id, detail: '当前供应商'})),
                    ...fallbackModels.filter(item => !item.name.startsWith(`provider:${draft.id}:`)).map(item =>
                      ({value: item.name, label: item.model, detail: item.endpoint}))]}
                  onChange={fallback => setDraft({...draft, models: draft.models.map(item =>
                    item.id === selectedModel.id ? {...item, fallback} : item)})}/></div>
              </div>
            </details>
            <details className="advanced" key={selectedModel.id + ':pricing'}>
              <summary>模型计价</summary><div>
                {([['input_price', '输入单价'], ['output_price', '输出单价']] as const)
                  .map(([field, label]) => <EditValue key={field} label={label} value={selectedModel[field]}>
                    <input value={selectedModel[field] ?? ''} inputMode="decimal" onChange={event => {
                      const price = event.target.value;
                      setDraft({...draft, models: draft.models.map(item => item.id === selectedModel.id ? {...item, [field]: price} : item)});
                    }}/>
                  </EditValue>)}
                <EditValue label="币种" value={selectedModel.currency}><PricingChoice kind="currency" value={selectedModel.currency ?? ''}
                  change={currency => setDraft({...draft, models: draft.models.map(item =>
                    item.id === selectedModel.id ? {...item, currency} : item)})}/></EditValue>
                <EditValue label="计价单位" value={selectedModel.units ?? 1000000}><PricingChoice kind="units" value={selectedModel.units ?? 1000000}
                  change={value => setDraft({...draft, models: draft.models.map(item =>
                    item.id === selectedModel.id ? {...item, units: value ? Number(value) : undefined} : item)})}/></EditValue>
              </div>
            </details>
          </>}
          <div className="provider-field-grid provider-network">
            <div className="select-field">API 协议<SelectMenu label="API 协议" value={draft.protocol}
              options={[{value: 'openai', label: 'OpenAI 兼容'}, {value: 'anthropic', label: 'Claude 兼容'}]}
              onChange={value => {setDraft({...draft, protocol: value as Provider['protocol']}); setDiagnostic(null);}}/></div>
            <div className="select-field">网络模式<SelectMenu label="网络模式" value={draft.network_mode}
              options={[{value: 'direct', label: '直连'}, {value: 'system', label: '跟随系统代理'}, {value: 'custom', label: '自定义代理'}]}
              onChange={value => {setDraft({...draft, network_mode: value as Provider['network_mode']}); setDiagnostic(null);}}/></div>
          </div>
          {draft.network_mode === 'custom' && <label>代理地址<input required type="url" value={draft.proxy_url}
            placeholder="http://127.0.0.1:7890"
            onChange={event => {setDraft({...draft, proxy_url: event.target.value}); setDiagnostic(null);}}/></label>}
        </fieldset>
        {diagnostic && <div className="provider-diagnostic" role="status">
          <strong>{diagnostic.model ? `${diagnostic.model} · ${diagnostic.error ? '推理测试失败' : '推理测试通过'}`
            : diagnostic.error ? '网络诊断失败' : '网络诊断通过（未测试推理）'}</strong>
          {diagnostic.error && <Help label="诊断详情">{diagnostic.error} · {diagnosticHints[diagnostic.error] ?? '检查服务和模型配置'}</Help>}
          <span>DNS {diagnostic.dns_ms === null ? '未测得' : `${diagnostic.dns_ms} ms`}</span>
          <span>TLS {diagnostic.tls_ms === null ? '未测得' : `${diagnostic.tls_ms} ms`}</span>
          <span>HTTP {diagnostic.http_status ?? '未收到'}</span>
        </div>}
        <footer className="modal-actions">
          <button type="button" className="secondary-button" onClick={() => {setDraft(null); setSecret(''); setFeedback('');}} disabled={busy}>返回</button>
          <button type="button" className="secondary-button" onClick={() => void operate('provider_test')} disabled={busy}>{selectedModel ? '连接测试' : '网络诊断'}</button>
          <button type="submit" className="primary-button" disabled={busy || !draft.models.length}>{busy ? '处理中…' : '保存供应商'}</button>
        </footer>
      </form>}
      {feedback && <p className="feedback provider-feedback" role="status"><Check size={16}/>{feedback}</p>}
    </section>
  </div>;
}

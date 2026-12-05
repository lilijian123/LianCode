import {ConfirmDialog, SelectMenu} from './overlays';
import {EditAction, EditValue, Help} from './compact-controls';
import {useEffect, useRef, useState} from 'react';
import {ArrowDown, ArrowUp, Check, Cloud, Eye, EyeOff, GripVertical, Pencil, Server, Trash2, X} from 'lucide-react';
import {applyModelSelection, modelsWithManualEntry, moveModel, providerPresets} from './provider-data';
import type {Provider, ProviderModel} from './provider-data';
import {CapabilitySettings, ModelMetadata, PricingChoice} from './model-metadata';
import type {Model} from './session';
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

const networkLabels = {direct: '直连', system: '跟随系统', custom: '自定义代理'};

export function ProviderSettings({request, refresh, running, createRequested, onCreateHandled, fallbackModels, onSaved}: {
  request: Request; refresh: () => Promise<void>; running: boolean;
  createRequested: boolean; onCreateHandled: () => void; fallbackModels: Model[];
  onSaved: () => void;
}) {
  const [providers, setProviders] = useState<Provider[]>([]);
  const [deleting, setDeleting] = useState<{id: string; label: string} | null>(null);
  const [mode, setMode] = useState<'connection' | 'models'>('connection');
  const [loaded, setLoaded] = useState(false);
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
  const providerForm = useRef<HTMLFormElement>(null);
  const original = providers.find(item => item.id === draft?.id);
  const savedCredential = original && (original.has_secret || original.allow_no_key)
    && original.endpoint === draft?.endpoint.trim();
  const selectedModel = draft?.models.find(item => item.id === testModel) ?? draft?.models[0];

  useEffect(() => {
    providerForm.current?.querySelector<HTMLElement>('[role="combobox"], button')?.focus();
  }, [draft?.id, mode]);

  function showError(error: unknown) {
    setFeedback(error instanceof Error ? error.message : String(error));
  }

  useEffect(() => {
    let mounted = true;
    request<{providers: Provider[]; active: string | null}>({op: 'provider_list'}).then(result => {
      if (mounted) {
        setProviders(result.providers);
        setActive(result.active);
        setLoaded(true);
      }
    }).catch(error => {if (mounted) showError(error);});
    return () => {mounted = false;};
  }, [request]);

  useEffect(() => {
    if (!createRequested) return;
    edit(blank());
    onCreateHandled();
  }, [createRequested]);

  function edit(provider: Provider, nextMode: 'connection' | 'models' = 'connection') {
    setMode(nextMode);
    setDraft({...provider});
    setSecret('');
    setVisible(false);
    setManual('');
    setCatalog(null);
    setDiagnostic(null);
    setTestModel('');
    setFeedback('');
  }

  async function operate(op: 'provider_activate' | 'provider_test' | 'provider_discover' | 'provider_save', card?: Provider) {
    if (busy) return;
    const provider = card ?? draft;
    if (!provider) return;
    const saved = card ?? original;
    const key = card ? '' : secret.trim();
    if (op !== 'provider_activate' && (!provider.endpoint.trim() || (!key && (!(saved?.has_secret || saved?.allow_no_key) ||
        saved.endpoint !== provider.endpoint.trim())))) {
      setFeedback('请填写端点地址与 API Key');
      return;
    }
    setBusy(true);
    setDiagnostic(null);
    setFeedback('');
    try {
      const args = {provider: {...provider, endpoint: provider.endpoint.trim(), name: provider.name.trim()}, secret: key};
      if (op === 'provider_discover') {
        const {models} = await request<{models: ProviderModel[]}>({op, ...args});
        setSelected(provider.models.map(model => model.id));
        setCatalog(models);
      } else if (op === 'provider_test') {
        const model = card ? provider.models[0] : selectedModel;
        const result = await request<{diagnostic: Diagnostic}>({op, ...args, ...(model && {model: model.id})});
        setDiagnostic(result.diagnostic);
      } else if (op === 'provider_save') {
        const models = catalog ? applyModelSelection(provider.models, catalog, selected) : provider.models;
        const result = await request<{provider: Provider; active: string | null}>({
          op, ...args, provider: {...args.provider, models: modelsWithManualEntry(models, manual)},
        });
        setProviders(previous => saved
          ? previous.map(item => item.id === result.provider.id ? result.provider : item) : [...previous, result.provider]);
        setActive(result.active);
        setSecret('');
        setVisible(false);
        setCatalog(null);
        if (mode === 'connection') edit(result.provider, 'models');
        else setDraft(null);
        await refresh();
        onSaved();
        if (mode === 'connection') {
          try {
            const {models} = await request<{models: ProviderModel[]}>({op: 'provider_discover', provider: result.provider});
            setSelected(result.provider.models.map(item => item.id));
            setCatalog(models);
          } catch (error) {
            setFeedback(`供应商已保存。拉取失败，可重试或手动添加模型。${error instanceof Error ? error.message : String(error)}`);
          }
        } else setFeedback('模型已保存');
      } else {
        const result = await request<{active: string}>({op, id: provider.id});
        setActive(result.active);
        await refresh();
        onSaved();
      }
    } catch (error) {
      showError(error);
    } finally {
      setBusy(false);
    }
  }

  async function removeConnection(target: NonNullable<typeof deleting>) {
    setDeleting(null);
    setBusy(true);
    setDiagnostic(null);
    setFeedback('');
    try {
      const result = await request<{active?: string | null}>({op: 'provider_delete', id: target.id});
      setProviders(items => items.filter(item => item.id !== target.id));
      setActive(result.active ?? null);
      await refresh();
      onSaved();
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
    setDraft({...draft, models: modelsWithManualEntry(draft.models, manual)});
    setManual('');
  }

  const diagnostics = diagnostic && <div className="provider-diagnostic" role="status">
          <strong>{diagnostic.model ? `${diagnostic.model} · ${diagnostic.error ? '推理测试失败' : '推理测试通过'}`
            : diagnostic.error ? '网络诊断失败' : '网络诊断通过（未测试推理）'}</strong>
          {diagnostic.error && <Help label="诊断详情">{diagnostic.error} · {diagnosticHints[diagnostic.error] ?? '检查服务和模型配置'}</Help>}
          <span>DNS {diagnostic.dns_ms === null ? '未测得' : `${diagnostic.dns_ms} ms`}</span>
          <span>TLS {diagnostic.tls_ms === null ? '未测得' : `${diagnostic.tls_ms} ms`}</span>
          <span>HTTP {diagnostic.http_status ?? '未收到'}</span>
        </div>;

  return <section className="providers-settings" aria-label="模型供应商">
    <div className="provider-list">
      {providers.map(item => <article className="settings-card provider-card" key={item.id}>
        <header className="provider-summary">
          <span className="provider-mark" aria-hidden="true">{item.preset ? item.name.slice(0, 2).toUpperCase() : <Server size={17}/>}</span>
          <div className="provider-identity"><h3>{item.name}</h3><small>{networkLabels[item.network_mode]} · {item.models.length} 个模型</small></div>
          <span className="provider-state" data-active={item.has_secret}>{item.has_secret ? '已配置 Key' : item.allow_no_key ? '无 Key' : '待配置 Key'}</span>
        </header>
        <div className="provider-chips">
          {item.models.slice(0, 4).map(model => <code key={model.id} title={model.id}>{model.id}</code>)}
          {item.models.length > 4 && <small>+{item.models.length - 4}</small>}
          {!item.models.length && <small>待启用模型</small>}
        </div>
        <div className="provider-card-actions">
          <button className="secondary-button" disabled={busy || !(item.has_secret || item.allow_no_key)} onClick={() => {
            edit(item, 'models'); void operate('provider_discover', item);
          }}>{item.models.length ? '拉取模型' : '拉取并勾选模型'}</button>
          <button className="secondary-button" disabled={busy} onClick={() => edit(item, 'models')}>管理模型</button>
          <button className="secondary-button" disabled={busy || !(item.has_secret || item.allow_no_key)} onClick={() => void operate('provider_test', item)}>测试连接</button>
          <button className="icon-button" title="编辑" aria-label={`编辑 ${item.name}`} disabled={busy} onClick={() => edit(item)}><Pencil size={15}/></button>
          <button className="icon-button" title="删除" aria-label={`删除 ${item.name}`} disabled={busy || running}
            onClick={() => setDeleting({id: item.id, label: item.name})}><Trash2 size={15}/></button>
          {active !== item.id && Boolean(item.models.length) && <button className="secondary-button" disabled={busy}
            onClick={() => void operate('provider_activate', item)}>设为默认</button>}
          {active === item.id && <small className="provider-default">默认供应商</small>}
        </div>
      </article>)}
      {loaded && !providers.length && <p className="provider-empty muted">添加供应商后可启用模型</p>}
    </div>
    {deleting && <ConfirmDialog message={`删除「${deleting.label}」及其凭据？历史回复会保留，此连接将无法继续调用。`}
      cancel={() => setDeleting(null)} confirm={() => void removeConnection(deleting)}/>}
    {draft && <div className="modal-backdrop"><section className="modal provider-modal" role="dialog" aria-modal="true" aria-labelledby="provider-form-title">
      <header className="modal-header"><h2 id="provider-form-title">{mode === 'models' ? `管理模型 · ${draft.name}` : original ? '编辑供应商' : '添加供应商'}</h2></header>
      <form ref={providerForm} className="connection-form provider-form" onKeyDown={event => {
        if (event.key !== 'Escape' || event.defaultPrevented || busy) return;
        event.preventDefault();
        setDraft(null);
        setSecret('');
        setFeedback('');
      }} onSubmit={event => {
        event.preventDefault();
        void operate('provider_save');
      }}>
        <fieldset disabled={busy}>
          {mode === 'connection' && <>
          <div className="provider-field-grid">
            <div className="select-field">厂商预设<SelectMenu label="厂商预设" value={draft.preset}
              options={[{value: '', label: '自定义'}, ...providerPresets.map(item => ({value: item.preset, label: item.name,
                detail: item.protocol === 'anthropic' ? 'Claude 兼容' : 'OpenAI 兼容'}))]}
              onChange={value => {
                const preset = providerPresets.find(item => item.preset === value);
                setDraft(preset ? {...draft, ...preset, proxy_url: ''} : {...draft, preset: ''});
                setDiagnostic(null);
              }}/></div>
          </div>
          <EditValue key={String(Boolean(savedCredential))} label="API Key"
            value={savedCredential ? original?.has_secret ? '••••••••' : '无 Key' : undefined} required={!savedCredential}>
            <span className="provider-secret">
            <input required={!savedCredential}
              type={visible ? 'text' : 'password'} autoComplete="off" value={secret}
              placeholder={original?.has_secret ? '留空保留已保存的密钥' : '输入供应商 API Key'}
              onChange={event => {setSecret(event.target.value); setDiagnostic(null);}}/>
            <button type="button" className="icon-button" aria-label={visible ? '隐藏 API Key' : '显示 API Key'} onClick={() => setVisible(!visible)}>
              {visible ? <EyeOff size={17}/> : <Eye size={17}/>}
            </button>
          </span></EditValue>
          <details className="advanced" open={draft.preset === 'custom-openai' && !original}>
            <summary>高级选项</summary>
            <EditValue label="名称" value={draft.name} required><input required value={draft.name} onChange={event => setDraft({...draft, name: event.target.value})}/></EditValue>
            <EditValue label="Base URL" value={draft.endpoint} required><input required type="url" value={draft.endpoint}
              onChange={event => {setDraft({...draft, endpoint: event.target.value}); setDiagnostic(null);}}/></EditValue>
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
          </details>
          </>}
          {mode === 'models' && <>
          <div className="provider-model-heading"><strong>模型列表</strong>
            <button ref={discoverTrigger} type="button" className="secondary-button" aria-expanded={catalog !== null}
              onClick={() => catalog ? setCatalog(null) : void operate('provider_discover')}>拉取模型</button>
          </div>
          {catalog && <section className="provider-catalog" aria-label="选择可用模型">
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
              setDraft({...draft, models: applyModelSelection(draft.models, catalog, selected)});
              setCatalog(null);
            }}>应用选中模型</button>
          </section>}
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
            <input aria-label="手动输入模型 ID" placeholder="多个模型 ID 用逗号或空格分隔" value={manual} onChange={event => setManual(event.target.value)}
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
          </>}
        </fieldset>
        {draft && diagnostics}
        {feedback && <p className="feedback provider-feedback" role="status">{feedback}</p>}
        <footer className="modal-actions">
          <button type="button" className="secondary-button" onClick={() => {setDraft(null); setSecret(''); setFeedback('');}} disabled={busy}>返回</button>
          <button type="button" className="secondary-button" onClick={() => void operate('provider_test')} disabled={busy}>{selectedModel ? '连接测试' : '网络诊断'}</button>
          <button type="submit" className="primary-button" disabled={busy || !draft.preset && !original && !draft.name.trim()}>{busy ? '处理中…' : mode === 'models' ? '保存模型' : '保存供应商'}</button>
        </footer>
      </form></section></div>}
      {!draft && diagnostics}
      {!draft && feedback && <p className="feedback provider-feedback" role="status"><Check size={16}/>{feedback}</p>}
    </section>;
}

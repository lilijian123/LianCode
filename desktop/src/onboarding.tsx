import {SelectMenu} from './overlays';
import {useState} from 'react';
import {Check, FolderOpen, MessageCircle} from 'lucide-react';
import {providerPresets} from './provider-data';
import type {Provider, ProviderModel} from './provider-data';
import {diagnosticHints} from './providers';
import type {Diagnostic} from './providers';

export type WorkbenchRequest = <T extends object = object>(data: Record<string, unknown>) => Promise<{ok: true} & T>;

export function Onboarding({request, modelReady, projectReady, refresh, pick, free, advanced}: {
  request: WorkbenchRequest; modelReady: boolean; projectReady: boolean; refresh: () => Promise<void>;
  pick: () => Promise<void>; free: () => Promise<void>; advanced: () => void;
}) {
  const [preset, setPreset] = useState<string>(providerPresets[0].preset);
  const [endpoint, setEndpoint] = useState(providerPresets[0].endpoint);
  const [secret, setSecret] = useState('');
  const [model, setModel] = useState('');
  const [busy, setBusy] = useState(false);
  const [diagnostic, setDiagnostic] = useState<Diagnostic | null>(null);
  const [message, setMessage] = useState('');
  const [id] = useState(() => crypto.randomUUID());

  async function connect() {
    const selection = providerPresets.find(item => item.preset === preset)!;
    setMessage('');
    setDiagnostic(null);
    setBusy(true);
    try {
      const draft: Provider = {...selection, id, endpoint: endpoint.trim(), proxy_url: '', models: []};
      const key = secret.trim();
      if (model.trim()) draft.models = [{id: model.trim(), context_tokens: null, max_output_tokens: null}];
      else {
        const {models} = await request<{models: ProviderModel[]}>({op: 'provider_discover', provider: draft, secret: key});
        if (!models.length) throw new Error('服务未列出可用模型，请填写模型 ID 后再测试。');
        draft.models = [models[0]];
      }
      const {diagnostic: result} = await request<{diagnostic: Diagnostic}>({
        op: 'provider_test', provider: draft, secret: key, model: draft.models[0].id,
      });
      setDiagnostic(result);
      if (result.error) {
        setMessage(diagnosticHints[result.error] ?? '推理测试未通过，请检查接口地址、模型 ID 或网络。');
        return;
      }
      await request({op: 'provider_save', provider: draft, secret: key});
      await request({op: 'provider_activate', id});
      setSecret('');
      await refresh();
    } catch (error) {
      const text = error instanceof Error ? error.message : String(error);
      setMessage(diagnosticHints[text] ?? text);
    } finally {
      setBusy(false);
    }
  }

  async function choose(action: () => Promise<void>) {
    setMessage('');
    setBusy(true);
    try {
      await action();
    } catch (error) {
      setMessage(error instanceof Error ? error.message : String(error));
    } finally {
      setBusy(false);
    }
  }

  return <section className="welcome onboarding" aria-label="首次启动引导">
    <h1>首次设置</h1>
    <ol>
      <li data-current={!modelReady}><span>{modelReady ? <Check size={14}/> : '1'}</span>连接模型</li>
      <li data-current={modelReady && !projectReady}><span>{projectReady ? <Check size={14}/> : '2'}</span>工作区</li>
    </ol>
    {!modelReady ? <form className="onboarding-form" onSubmit={event => {event.preventDefault(); void connect();}}>
      <fieldset disabled={busy}>
        <div className="select-field">供应商预设<SelectMenu label="供应商预设" value={preset}
          options={providerPresets.map(item => ({value: item.preset, label: item.name,
            detail: item.protocol === 'anthropic' ? 'Claude 兼容' : 'OpenAI 兼容'}))}
          onChange={value => {
            setPreset(value);
            setEndpoint(providerPresets.find(item => item.preset === value)!.endpoint);
            setSecret('');
            setModel('');
            setDiagnostic(null);
            setMessage('');
          }}/></div>
        <label>API Key<input type="password" autoComplete="off" required value={secret}
          onChange={event => setSecret(event.target.value)}/></label>
        <details className="advanced"><summary>连接选项</summary>
          <label>API 地址<input type="url" value={endpoint} onChange={event => setEndpoint(event.target.value)}/></label>
          <label>模型 ID<input value={model} placeholder="自动获取" onChange={event => setModel(event.target.value)}/></label>
        </details>
      </fieldset>
      {diagnostic && <div className="onboarding-diagnostics" role="status">
        <span>DNS {diagnostic.dns_ms === null ? '—' : `${diagnostic.dns_ms} ms`}</span>
        <span>TLS {diagnostic.tls_ms === null ? '—' : `${diagnostic.tls_ms} ms`}</span>
        <span>HTTP {diagnostic.http_status ?? '—'}</span>
      </div>}
      <div className="onboarding-actions">
        <button type="button" className="secondary-button" onClick={advanced} disabled={busy}>高级配置</button>
        <button type="submit" className="primary-button" disabled={busy || !secret.trim()}>
          {busy ? '正在测试…' : '测试并继续'}</button>
      </div>
    </form> : <div className="onboarding-actions">
      <button type="button" className="primary-button" disabled={busy} onClick={() => void choose(pick)}><FolderOpen size={16}/> 选择本地项目</button>
      <button type="button" className="secondary-button" disabled={busy} onClick={() => void choose(free)}><MessageCircle size={16}/> 开启自由对话</button>
    </div>}
    {message && <div className="feedback" role="alert">{message}</div>}
  </section>;
}

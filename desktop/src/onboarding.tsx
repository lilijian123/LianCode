import {useState} from 'react';
import {Check, FolderOpen, MessageCircle} from 'lucide-react';

export type WorkbenchRequest = <T extends object = object>(data: Record<string, unknown>) => Promise<{ok: true} & T>;

export function Onboarding({modelReady, projectReady, pick, free, openModels}: {
  modelReady: boolean; projectReady: boolean; pick: () => Promise<void>; free: () => Promise<void>; openModels: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');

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
    {!modelReady ? <div className="onboarding-actions">
      <button type="button" className="primary-button" onClick={openModels}>配置供应商与模型</button>
    </div> : <div className="onboarding-actions">
      <button type="button" className="primary-button" disabled={busy} onClick={() => void choose(pick)}><FolderOpen size={16}/> 选择本地项目</button>
      <button type="button" className="secondary-button" disabled={busy} onClick={() => void choose(free)}><MessageCircle size={16}/> 开启自由对话</button>
    </div>}
    {message && <div className="feedback" role="alert">{message}</div>}
  </section>;
}

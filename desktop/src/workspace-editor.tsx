import {SelectMenu} from './overlays';
import {EditValue} from './compact-controls';
import {useState} from 'react';
import {FolderOpen, Plus, Trash2, X} from 'lucide-react';
import type {ProjectDetails} from './session';
import './workspace-editor.css';

export function WorkspaceEditor({initial, create, pick, save, close}: {
  initial: ProjectDetails; create: boolean; pick: () => Promise<string | null>;
  save: (data: ProjectDetails) => Promise<void>; close: () => void;
}) {
  const [draft, setDraft] = useState(initial);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const updateSource = (index: number, source: ProjectDetails['sources'][number]) => {
    setDraft({...draft, sources: draft.sources.map((item, offset) => index === offset ? source : item)});
  };
  return <div className="modal-backdrop">
    <form className="modal workspace-editor connection-form" role="dialog" aria-modal="true" aria-labelledby="workspace-editor-title"
      onSubmit={async event => {
        event.preventDefault();
        setBusy(true);
        setError('');
        try {
          await save({...draft, name: draft.name.trim(), path: draft.path.trim(),
            sources: draft.sources.map(source => ({...source, value: source.value.trim()}))});
        } catch (error) {
          setError(error instanceof Error ? error.message : String(error));
        } finally {
          setBusy(false);
        }
      }}>
      <header className="modal-header"><h2 id="workspace-editor-title">{create ? '新建项目' : '项目详情'}</h2>
        <button className="icon-button" type="button" aria-label="关闭项目详情" onClick={close} disabled={busy}><X size={19}/></button>
      </header>
      <fieldset disabled={busy}>
        <EditValue label="项目名称" value={draft.name} required><input required value={draft.name} onChange={event => setDraft({...draft, name: event.target.value})}/></EditValue>
        <div className="workspace-path">
          {create ? <EditValue label="路径" value={draft.path} required><input required placeholder="D:\\code\\project" value={draft.path}
            onChange={event => setDraft({...draft, path: event.target.value})}/></EditValue>
            : <div className="setting-value"><span>路径</span><strong title={draft.path}>{draft.path}</strong></div>}
          {create && <button className="secondary-button" type="button" onClick={async () => {
            try {
              const path = await pick();
              if (path) setDraft(current => ({...current, path, name: current.name || path.split(/[\\/]+/).filter(Boolean).at(-1) || path}));
            } catch (error) {
              setError(error instanceof Error ? error.message : String(error));
            }
          }}><FolderOpen size={15}/> 浏览</button>}
        </div>
        {!create && <section className="workspace-sources" aria-label="项目源">
          <header><h3>项目源</h3><button className="secondary-button" type="button"
            onClick={() => setDraft({...draft, sources: [...draft.sources, {kind: 'local', value: ''}]})}><Plus size={15}/> 添加源</button></header>
          {draft.sources.map((source, index) => <div className="workspace-source" key={index}>
            <SelectMenu label={`来源 ${index + 1} 类型`} value={source.kind}
              options={[{value: 'local', label: '本地目录'}, {value: 'git', label: 'Git 仓库 URL'}]}
              onChange={value => updateSource(index, {...source, kind: value as 'local' | 'git'})}/>
            <EditValue label={`来源 ${index + 1}`} value={source.value} required><input aria-label={`来源 ${index + 1} 地址`} required value={source.value}
              placeholder={source.kind === 'git' ? 'https://git.example.com/repo.git' : 'D:\\code\\shared'}
              onChange={event => updateSource(index, {...source, value: event.currentTarget.value})}/></EditValue>
            <button type="button" className="icon-button" aria-label={`移除来源 ${index + 1}`}
              onClick={() => setDraft({...draft, sources: draft.sources.filter((_, offset) => offset !== index)})}><Trash2 size={15}/></button>
          </div>)}
        </section>}
      </fieldset>
      {error && <p className="feedback" role="alert">{error}</p>}
      <footer className="modal-actions"><button className="secondary-button" type="button" onClick={close} disabled={busy}>取消</button>
        <button className="primary-button" type="submit" disabled={busy}>{create ? '创建项目' : '保存项目'}</button></footer>
    </form>
  </div>;
}

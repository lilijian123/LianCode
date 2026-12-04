import {useState} from 'react';
import {FolderOpen, ShieldAlert} from 'lucide-react';
import {approvalRejection} from './composer-context';
import type {Approval} from './session';

function ApprovalPreview({approval}: {approval: Approval}) {
  const [title, target, ...details] = approval.description.split(/\r?\n/);
  const {preview} = approval;
  return <div className="approval-preview">
    <strong>{title}</strong>
    {(preview?.target || target) && <div className="approval-target">
      <FolderOpen size={14}/>{preview?.kind === 'command' && <b>工作目录</b>}<code>{preview?.target || target}</code>
    </div>}
    {preview?.kind === 'command' ? <>
      <pre className="approval-command" aria-label="完整命令"><code>{preview.command}</code></pre>
      <p className="approval-risk"><ShieldAlert size={15}/>{preview.risk}</p>
      {preview.detail && <pre className="approval-command">{preview.detail}</pre>}
    </> : (preview?.diff || details.length > 0) && <div className="approval-preview-lines"
      aria-label={preview ? '文件差异' : '操作预览'}>
      {(preview ? preview.diff.split('\n') : details).map((line, index) =>
        <div key={index} className={line.startsWith('@@') || line.startsWith('+++') || line.startsWith('---') ? 'hunk'
          : line.startsWith('+') ? 'addition' : line.startsWith('-') ? 'deletion' : undefined}>{line || '\u00a0'}</div>)}
    </div>}
  </div>;
}

export function ApprovalCard({approval, busy, respond}: {
  approval: Approval; busy: boolean; respond: (operation: Record<string, unknown>) => Promise<void>;
}) {
  const [feedback, setFeedback] = useState<string | null>(null);
  const decision = approvalRejection(approval, feedback ?? '');
  const base = {op: 'approve', approval_id: approval.approval_id};
  return <section className="approval" aria-label="权限审批">
    <div className="approval-heading"><ShieldAlert size={18}/> 权限审批</div>
    <ApprovalPreview approval={approval}/>
    {feedback !== null && <form className="approval-feedback" onSubmit={event => {
      event.preventDefault();
      if (decision && !busy) void respond(decision);
    }}>
      <input aria-label="修改意见" autoFocus maxLength={500} placeholder="一句话说明希望 Agent 如何修改"
        value={feedback} disabled={busy} onChange={event => setFeedback(event.target.value)}/>
      <button type="submit" className="secondary-button" disabled={!decision || busy}>发送拒绝意见</button>
    </form>}
    <div className="approval-actions">
      <button className="secondary-button" disabled={busy} onClick={() => void respond({...base, allow: false})}>拒绝</button>
      <button className="secondary-button" disabled={busy} aria-expanded={feedback !== null}
        onClick={() => setFeedback(value => value === null ? '' : null)}>拒绝并给出修改意见</button>
      {approval.can_reuse && <button className="secondary-button" disabled={busy}
        onClick={() => void respond({...base, allow: true, reuse: true})}>{approval.reuse_label ?? '本轮允许同一操作'}</button>}
      <button className="primary-button" disabled={busy} onClick={() => void respond({...base, allow: true})}>仅本次允许</button>
    </div>
  </section>;
}

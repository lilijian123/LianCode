import {useState} from 'react';
import {ChevronDown, FolderOpen, ShieldAlert} from 'lucide-react';
import {DropdownMenu} from './overlays';
import {Help} from './compact-controls';
import {approvalDiffExcerpt, approvalRejection} from './composer-context';
import type {Approval} from './session';

function ApprovalPreview({approval}: {approval: Approval}) {
  const [title, target, ...details] = approval.description.split(/\r?\n/);
  const {preview} = approval;
  const lines = preview?.kind === 'diff' ? preview.diff.split('\n') : details;
  const renderLines = (values: string[]) => values.map((line, index) =>
    <div key={index} className={line.startsWith('@@') || line.startsWith('+++') || line.startsWith('---') ? 'hunk'
      : line.startsWith('+') ? 'addition' : line.startsWith('-') ? 'deletion' : undefined}>{line || '\u00a0'}</div>);
  return <div className="approval-preview">
    <strong>{title}</strong>
    {(preview?.target || target) && <div className="approval-target">
      <FolderOpen size={14}/>{preview?.kind === 'command' && <b>工作目录</b>}<code>{preview?.target || target}</code>
    </div>}
    {preview?.kind === 'office' ?
      <div className="approval-preview-lines office-outline" aria-label="办公文件内容预览" tabIndex={0}>{preview.content}</div>
    : preview?.kind === 'command' ? <>
      <pre className="approval-command" aria-label="完整命令"><code>{preview.command}</code></pre>
      <p className="approval-risk"><ShieldAlert size={15}/>{preview.risk}</p>
      {preview.detail && <Help label="风险依据"><pre>{preview.detail}</pre></Help>}
    </> : lines.length > 0 && <>
      <div className="approval-preview-lines" aria-label={preview ? '文件差异片段' : '操作预览'}>{renderLines(approvalDiffExcerpt(lines))}</div>
      {lines.length > 6 && <details><summary>更多差异</summary>
        <div className="approval-preview-lines" aria-label="差异预览">{renderLines(lines)}</div>
      </details>}
    </>}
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
    {feedback !== null && <form className="approval-feedback" onKeyDown={event => {
      if (event.key !== 'Escape' || event.nativeEvent.isComposing || busy) return;
      event.preventDefault();
      setFeedback(null);
      event.currentTarget.parentElement?.querySelector<HTMLElement>('button[aria-label="拒绝选项"]')?.focus();
    }} onSubmit={event => {
      event.preventDefault();
      if (decision && !busy) void respond(decision);
    }}>
      <input aria-label="修改意见" autoFocus maxLength={500} placeholder="修改意见"
        value={feedback} disabled={busy} onChange={event => setFeedback(event.target.value)}/>
      <button type="submit" className="secondary-button" disabled={!decision || busy}>发送</button>
      <button type="button" className="secondary-button" disabled={busy} onClick={() => setFeedback(null)}>取消</button>
    </form>}
    <div className="approval-actions">
      <button className="secondary-button" disabled={busy} onClick={() => void respond({...base, allow: false})}>拒绝</button>
      <DropdownMenu label="拒绝选项" trigger={<ChevronDown size={14}/>} side="up" disabled={busy}
        items={[{value: 'feedback', label: '拒绝并反馈', run: () => setFeedback('')}]} />
      {approval.can_reuse && <button className="secondary-button" disabled={busy}
        title={approval.reuse_label} onClick={() => void respond({...base, allow: true, reuse: true})}>本轮同类</button>}
      <button className="primary-button" disabled={busy} onClick={() => void respond({...base, allow: true})}>批准</button>
    </div>
  </section>;
}

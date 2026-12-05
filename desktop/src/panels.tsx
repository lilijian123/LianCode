import type { ReactNode } from 'react';
import { Braces, X } from 'lucide-react';
import { ExecutionActivity, FileReview } from './activity';
import type { SessionEvent } from './session';
import { sessionSpend } from './conversation-metrics';
import type { conversationMetrics } from './conversation-metrics';

export { toolStatus } from './activity';

export type Pane = 'files' | 'review' | 'activity' | 'usage';

const labels: Record<Pane, string> = {files: '文件', review: '审阅', activity: '活动', usage: '用量'};

export function Inspector({pane, onPane, events, metrics, close, files}: {
  pane: Pane; onPane: (value: Pane) => void; events: SessionEvent[];
  metrics: ReturnType<typeof conversationMetrics>; close: () => void; files: ReactNode;
}) {
  const usage = events.filter(event => event.kind === 'usage').map(event =>
    event.data as Partial<Record<'prompt_tokens' | 'completion_tokens' | 'total_tokens', number | null>>
      & {cost?: string; currency?: string});
  const spend = sessionSpend(events);

  return <aside className="inspector" aria-label="对话详情">
    <header className="inspector-header">
      <div className="pane-tabs" aria-label="详情视图">
        {(Object.keys(labels) as Pane[]).map(tab =>
          <button key={tab} className={tab === pane ? 'selected' : ''} onClick={() => onPane(tab)} aria-pressed={tab === pane}>{labels[tab]}</button>)}
      </div>
      <button className="icon-button" aria-label="关闭详情" title="关闭详情" onClick={close}><X size={17}/></button>
    </header>
    <div className="inspector-body">
      {pane === 'files' && files}
      {pane === 'review' && <FileReview events={events}/>}
      {pane === 'activity' && <ExecutionActivity events={events}/>}
      {pane === 'usage' && <>
        <h2><Braces size={16}/> 最近请求</h2>
        <dl className="usage-list context-usage">
          <div><dt>上下文输入 / 窗口</dt><dd>{metrics.input === null ? '未报告' :
            `${metrics.estimated ? '约 ' : ''}${metrics.input.toLocaleString('zh-CN')} / ${metrics.limit?.toLocaleString('zh-CN') ?? '—'}`}</dd></div>
          <div><dt>缓存命中 Token</dt><dd>{metrics.cache === null ? '未报告' : `${metrics.cached?.toLocaleString('zh-CN')}（${metrics.cache.toFixed(1)}%）`}</dd></div>
        </dl>
        <h2><Braces size={16}/> 会话用量</h2>
        <dl className="usage-list">
          {([['输入 Token', 'prompt_tokens'], ['输出 Token', 'completion_tokens'], ['合计 Token', 'total_tokens']] as const)
            .map(([label, key]) => {
              const known = usage.map(row => row[key]).filter(value => typeof value === 'number');
              return <div key={key}><dt>{label}</dt>
                <dd>{known.length ? known.reduce((sum, count) => sum + count, 0).toLocaleString('zh-CN')
                  + (known.length < usage.length ? '（部分）' : '') : '未报告'}</dd></div>;
            })}
          <div><dt>估算费用</dt><dd>{spend.label}</dd></div>
        </dl>
      </>}
    </div>
  </aside>;
}

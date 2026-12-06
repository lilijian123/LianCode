import {useId, useLayoutEffect, useRef, useState} from 'react';
import {contextSections, contextTone} from './conversation-metrics';
import type {CompactOutcome, conversationMetrics} from './conversation-metrics';
import {Popover} from './overlays';
import './context-gauge.css';

const tokenCount = new Intl.NumberFormat('en', {notation: 'compact', maximumFractionDigits: 1});
const labels = {
  system_and_rules: '系统与规则', memory: '项目记忆', history: '对话历史',
  tool_outputs: '工具调用与回执', remaining: '剩余空间',
};
const outcomes = {saved: '已保存会话摘要', empty: '当前没有可压缩的历史', failed: '摘要压缩失败', stopped: '已停止摘要压缩'};

export function ContextGauge({metrics, threshold, busy, canCompact, outcome, compact}: {
  metrics: ReturnType<typeof conversationMetrics>; threshold?: number; busy: boolean; canCompact: boolean;
  outcome: CompactOutcome | null; compact: () => void;
}) {
  const anchor = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);
  const content = useRef<HTMLElement>(null);
  const id = useId();
  const {breakdown, fill, input, limit, estimated} = metrics;
  const compactPercent = threshold ?? metrics.compactPercent;
  const total = `${input === null ? '—' : `${estimated ? '≈' : ''}${tokenCount.format(input)}`} / ${limit === null ? '—' : tokenCount.format(limit)}`;
  useLayoutEffect(() => {
    if (open) content.current?.focus({preventScroll: true});
  }, [open]);
  return <>
    <button ref={anchor} type="button" className="context-gauge" aria-expanded={open} aria-controls={open ? id : undefined}
      aria-label={`上下文占用 ${total}`} title="上下文构成" data-tone={contextTone(fill)} onClick={() => setOpen(!open)}>
      <svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true">
        <circle className="context-ring-track" cx="8" cy="8" r="5.5" fill="none" strokeWidth="2"/>
        <circle className="context-ring-fill" cx="8" cy="8" r="5.5" fill="none" strokeWidth="2"
          pathLength="100" strokeDasharray={`${fill ?? 0} 100`} transform="rotate(-90 8 8)"/>
      </svg>
      {total}
    </button>
    {open && <Popover anchor={anchor} side="up" className="context-popover" close={restore => {
      setOpen(false);
      if (restore) anchor.current?.focus();
    }}>
      <section ref={content} className="context-content" id={id} tabIndex={-1} aria-label="上下文构成">
        <header><strong>上下文构成</strong>{breakdown && <small>估算</small>}</header>
        {breakdown ? <>
          <div className="context-segments" aria-hidden="true">
            {contextSections.map(key => <span key={key} data-section={key} style={{width: `${breakdown[key].percent}%`}}/>)}
          </div>
          <dl className="context-legend">
            {contextSections.map(key => <div key={key}>
              <dt><i data-section={key}/>{labels[key]}</dt>
              <dd>{breakdown[key].tokens.toLocaleString('zh-CN')} <small>{breakdown[key].percent.toFixed(1)}%</small></dd>
            </div>)}
          </dl>
        </> : <p className="muted">暂无构成统计</p>}
        <footer>
          <small>自动压缩 {compactPercent === undefined ? '—' : `${compactPercent}%`}</small>
          <button type="button" className="secondary-button" disabled={!canCompact} onClick={compact}>
            {busy ? '正在压缩…' : '立即压缩摘要'}
          </button>
        </footer>
        {outcome && <p role="status" className="context-result">{outcomes[outcome]}</p>}
      </section>
    </Popover>}
  </>;
}

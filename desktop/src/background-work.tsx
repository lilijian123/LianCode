import {useEffect, useRef, useState} from 'react';
import {Activity, Bot, ChevronDown, GitBranch, Terminal, X} from 'lucide-react';
import type {BackgroundWork, SessionEvent} from './session';
import './background-work.css';

const kinds = {
  command: {icon: Terminal, label: '后台命令'},
  subagent: {icon: Bot, label: '子代理'},
  worktree: {icon: GitBranch, label: 'Worktree'},
};
const statuses = {running: '运行中', stopping: '正在终止', completed: '已完成', stopped: '已终止', failed: '失败'};

export function BackgroundWorkBar({jobs, events, connected, stop}: {
  jobs: BackgroundWork[]; events: SessionEvent[]; connected: boolean; stop: (id: string) => Promise<void>;
}) {
  const [expanded, setExpanded] = useState(true);
  const [selected, setSelected] = useState<string | null>(null);
  const [now, setNow] = useState(Date.now);
  const [stopping, setStopping] = useState<string[]>([]);
  const launcher = useRef<HTMLButtonElement | null>(null);
  const closeButton = useRef<HTMLButtonElement>(null);
  const dialog = useRef<HTMLElement>(null);
  const log = useRef<HTMLPreElement>(null);
  const followsLog = useRef(true);
  const finished = selected && events.findLast(event =>
    event.kind === 'background_work_finished' && (event.data as BackgroundWork).id === selected);
  const item = jobs.find(job => job.id === selected) ?? (finished ? finished.data as BackgroundWork : undefined);
  const logOpen = Boolean(item);
  const busy = jobs.length > 0;

  useEffect(() => {
    if (!busy) return;
    setNow(Date.now());
    const clock = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(clock);
  }, [busy]);

  useEffect(() => {
    if (!logOpen) return;
    closeButton.current?.focus();
    function escape(event: KeyboardEvent) {
      if (event.key === 'Tab') {
        const options = [...(dialog.current?.querySelectorAll<HTMLElement>('button:not(:disabled), [tabindex="0"]') ?? [])];
        const index = options.indexOf(document.activeElement as HTMLElement);
        if (options.length) {
          event.preventDefault();
          options[(index + (event.shiftKey ? options.length - 1 : 1)) % options.length].focus();
        }
        return;
      }
      if (event.key !== 'Escape' || event.isComposing) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      setSelected(null);
    }
    window.addEventListener('keydown', escape, true);
    return () => {
      window.removeEventListener('keydown', escape, true);
      if (launcher.current?.isConnected) launcher.current.focus();
    };
  }, [logOpen]);

  useEffect(() => {
    if (log.current && followsLog.current) log.current.scrollTop = log.current.scrollHeight;
  }, [item && item.log]);

  async function stopJob(id: string) {
    setStopping(previous => [...previous, id]);
    try {
      await stop(id);
    } finally {
      setStopping(previous => previous.filter(value => value !== id));
    }
  }

  return <>
    {jobs.length > 0 && <section className="background-work-bar" aria-label="活跃后台任务">
      <button type="button" className="background-work-toggle" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
        <Activity size={14} aria-hidden="true"/> 活跃后台任务 <strong>{jobs.length}</strong>
        <ChevronDown size={13} aria-hidden="true"/>
      </button>
      {expanded && <ul className="background-work-items">
        {jobs.map(job => {
          const {icon: Icon, label} = kinds[job.kind];
          const seconds = Math.max(0, Math.floor((now - job.started_ms) / 1000));
          return <li key={job.id}>
            <button type="button" className="background-work-pill" aria-label={`查看 ${job.label} 日志`} onClick={event => {
              launcher.current = event.currentTarget;
              followsLog.current = true;
              setSelected(job.id);
            }}>
              <Icon size={14} aria-label={label}/><strong title={job.label}>{job.label}</strong>
              <span title={job.action}>{job.action}</span>
              <time>{Math.floor(seconds / 60)}:{String(seconds % 60).padStart(2, '0')}</time>
            </button>
            <button type="button" className="background-work-stop" aria-label={`终止 ${job.label}`}
              disabled={!connected || job.status !== 'running' || stopping.includes(job.id)}
              onClick={() => void stopJob(job.id)}>{job.status === 'stopping' ? '终止中' : '终止'}</button>
          </li>;
        })}
      </ul>}
    </section>}
    {item && <div className="modal-backdrop"><section ref={dialog} className="modal background-work-log" role="dialog" aria-modal="true" aria-label={`${item.label} 日志`}>
      <header className="modal-header">
        <h2>{item.label}</h2><span className="muted">{statuses[item.status]}</span>
        <button ref={closeButton} type="button" className="icon-button" aria-label="关闭任务日志" onClick={() => setSelected(null)}><X size={16}/></button>
      </header>
      {item.truncated && <small className="muted">显示最近的输出</small>}
      <pre ref={log} tabIndex={0} aria-label="任务输出" onScroll={event => {
        const el = event.currentTarget;
        followsLog.current = el.scrollHeight - el.scrollTop - el.clientHeight < 12;
      }}>{item.log || '暂无输出'}</pre>
      <footer className="modal-actions">
        <button type="button" className="secondary-button" disabled={!connected || item.status !== 'running' || stopping.includes(item.id)}
          onClick={() => void stopJob(item.id)}>终止任务</button>
      </footer>
    </section></div>}
  </>;
}

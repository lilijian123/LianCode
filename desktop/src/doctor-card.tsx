import {Stethoscope} from 'lucide-react';
import './doctor-card.css';

type DoctorCheck = {id: string; label: string; status: 'ok' | 'warning' | 'error'; detail: string;
  elapsed_ms: number; suggestion?: string};

export type DoctorReport = {id: string; after_message_id: number; checks: DoctorCheck[]};

const statusLabels = {ok: '正常', warning: '注意', error: '异常'};

function CheckList({checks}: {checks: DoctorCheck[]}) {
  return <ul className="doctor-checks">
    {checks.map(check => <li key={check.id} data-status={check.status}>
      <i aria-hidden="true"/><strong>{check.label}</strong>
      <small>{statusLabels[check.status]} · {check.elapsed_ms} ms</small>
      <p>{check.detail}{check.suggestion && <span>{check.suggestion}</span>}</p>
    </li>)}
  </ul>;
}

export function DoctorCard({report}: {report: DoctorReport}) {
  const healthy = report.checks.filter(check => check.status === 'ok');
  const issues = report.checks.filter(check => check.status !== 'ok');
  return <section className="doctor-card" aria-label="环境体检">
    <header><Stethoscope size={16} aria-hidden="true"/><strong>环境体检</strong><small>/doctor</small></header>
    {issues.length > 0 && <CheckList checks={issues}/>}
    {healthy.length > 0 && <details open={!issues.length}>
      <summary>正常项 {healthy.length}</summary>
      <CheckList checks={healthy}/>
    </details>}
  </section>;
}

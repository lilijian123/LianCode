import {Stethoscope} from 'lucide-react';
import {doctorAction, doctorGroups, statusLabels, type DoctorCheck, type DoctorReport} from './doctor-data';
import './doctor-card.css';

type OpenSettings = (target: 'search' | 'catalog') => void;

function CheckList({checks, open}: {checks: DoctorCheck[]; open: OpenSettings}) {
  return <ul className="doctor-checks">
    {checks.map(check => {
      const target = doctorAction(check);
      return <li key={check.id} data-status={check.status}>
        <i aria-hidden="true"/><strong>{check.label}</strong>
        <small>{statusLabels[check.status]}{check.status !== 'skipped' && check.status !== 'disabled' &&
          ` · ${check.elapsed_ms} ms`}</small>
        <p>{check.detail}{check.suggestion && <span>{check.suggestion}</span>}
          {target && <button type="button" onClick={() => open(target)}>
            {target === 'catalog' ? '工具权限' : '搜索设置'}
          </button>}
        </p>
      </li>;
    })}
  </ul>;
}

export function DoctorCard({report, open}: {report: DoctorReport; open: OpenSettings}) {
  const {healthy, issues, optional} = doctorGroups(report.checks);
  return <section className="doctor-card" aria-label="环境体检">
    <header><Stethoscope size={16} aria-hidden="true"/><strong>环境体检</strong><small>/doctor</small></header>
    {issues.length > 0 && <CheckList checks={issues} open={open}/>}
    {optional.length > 0 && <CheckList checks={optional} open={open}/>}
    {healthy.length > 0 && <details open={!issues.length}>
      <summary>正常项 {healthy.length}</summary>
      <CheckList checks={healthy} open={open}/>
    </details>}
  </section>;
}

import {useRef, useState} from 'react';
import type {ReactNode} from 'react';
import {Pencil, Search, X} from 'lucide-react';
import {InfoPopover} from './overlays';

export function Help({label, children}: {label: string; children: ReactNode}) {
  return <InfoPopover label={label} trigger="?" className="compact-help">{children}</InfoPopover>;
}

export function EditAction({label, children, disabled}: {
  label: string; children: ReactNode; disabled?: boolean;
}) {
  const [open, setOpen] = useState(false);
  return <div className="action-editor" onKeyDown={event => {
    if (event.key !== 'Escape' || event.defaultPrevented || event.nativeEvent.isComposing || !open) return;
    event.preventDefault();
    setOpen(false);
    event.currentTarget.querySelector('button')?.focus();
  }}>
    <button type="button" className="secondary-button" disabled={disabled} aria-expanded={open}
      onClick={() => setOpen(value => !value)}>{open ? <><X size={14}/> 收起</> : label}</button>
    {open && <div className="action-fields">{children}</div>}
  </div>;
}

export function SearchToggle({label, children, onClose}: {label: string; children: ReactNode; onClose?: () => void}) {
  const [open, setOpen] = useState(false);
  function close() {
    setOpen(false);
    onClose?.();
  }
  return <div className="compact-search" onKeyDown={event => {
    if (event.key === 'Escape' && open) {
      event.preventDefault();
      close();
      event.currentTarget.querySelector('button')?.focus();
    }
  }}>
    <button type="button" className="icon-button" title={label} aria-label={label} aria-expanded={open} onClick={() => {
      if (open) close();
      else setOpen(true);
    }}>{open ? <X size={15}/> : <Search size={15}/>}</button>
    {open && children}
  </div>;
}

export function EditValue({label, value, children, required = false}: {
  label: string; value?: string | number; children: ReactNode; required?: boolean;
}) {
  const [editing, setEditing] = useState(() => required && !value);
  const input = useRef<HTMLLabelElement>(null);
  if (editing) return <label ref={input}>{label}{children}</label>;
  return <div className="setting-value">
    <span>{label}</span><strong title={String(value ?? '')}>{value === '' || value == null ? '未设置' : value}</strong>
    <button type="button" className="icon-button" aria-label={`编辑${label}`} title={`编辑${label}`}
      onClick={() => {
        setEditing(true);
        requestAnimationFrame(() => input.current?.querySelector<HTMLElement>('input, textarea, [role="combobox"]')?.focus());
      }}><Pencil size={14}/></button>
  </div>;
}

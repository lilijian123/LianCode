import {useId, useLayoutEffect, useRef, useState} from 'react';
import type {KeyboardEvent, ReactNode, RefObject} from 'react';
import {createPortal} from 'react-dom';
import {Check, ChevronDown} from 'lucide-react';
import {nextMenuIndex, overlayPosition} from './overlay-data';
import type {Anchor, Side} from './overlay-data';

const openLayers: HTMLElement[] = [];

type Placement = {anchor: RefObject<HTMLElement | null>; point?: Anchor; side?: Side; alignEnd?: boolean};
type PopoverProps = Placement & {close: (restoreFocus: boolean) => void; children: ReactNode; className?: string;
  keepOpen?: RefObject<HTMLElement | null>};

export function Popover({anchor, point, side = 'down', alignEnd = false, close, children, className = '', keepOpen}: PopoverProps) {
  const panel = useRef<HTMLDivElement>(null);
  const dismiss = useRef(close);
  dismiss.current = close;
  const scope = anchor.current?.closest('[role="dialog"], [role="alertdialog"]') ?? document.body;

  useLayoutEffect(() => {
    const root = panel.current!;
    function position() {
      const rect = point ?? anchor.current?.getBoundingClientRect();
      if (!rect) return;
      const contentHeight = root.scrollHeight + root.offsetHeight - root.clientHeight;
      const layout = overlayPosition(rect, root.offsetWidth, contentHeight, innerWidth, innerHeight, side, alignEnd, point ? 0 : 6);
      Object.assign(root.style, {left: `${layout.left}px`, top: `${layout.top}px`, maxHeight: `${layout.maxHeight}px`});
      root.dataset.side = layout.side;
    }
    const topLayer = () => openLayers.at(-1) === root;
    function press(event: globalThis.KeyboardEvent) {
      if (!topLayer() || event.key !== 'Escape' || event.isComposing || event.keyCode === 229) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      dismiss.current(true);
    }
    function pointer(event: PointerEvent) {
      if (topLayer() && event.target instanceof Node &&
          !root.contains(event.target) && !anchor.current?.contains(event.target) &&
          !keepOpen?.current?.contains(event.target)) dismiss.current(false);
    }
    openLayers.push(root);
    position();
    const observer = new ResizeObserver(position);
    observer.observe(root);
    if (root.firstElementChild) observer.observe(root.firstElementChild);
    if (anchor.current) observer.observe(anchor.current);
    window.addEventListener('resize', position);
    window.addEventListener('scroll', position, true);
    window.addEventListener('keydown', press, true);
    window.addEventListener('pointerdown', pointer, true);
    return () => {
      openLayers.splice(openLayers.lastIndexOf(root), 1);
      observer.disconnect();
      window.removeEventListener('resize', position);
      window.removeEventListener('scroll', position, true);
      window.removeEventListener('keydown', press, true);
      window.removeEventListener('pointerdown', pointer, true);
    };
  }, [anchor, point, side, alignEnd, keepOpen]);

  return createPortal(<div ref={panel} className={`overlay-panel ${className}`}><div>{children}</div></div>, scope);
}

export type MenuItem = {value: string; label: string; detail?: ReactNode; icon?: ReactNode; disabled?: boolean;
  danger?: boolean; run?: () => void};

export function MenuItems({items, choose, label, id, kind = 'menu', value, active, onActive,
  takeFocus = true, children}: {
  items: MenuItem[]; choose: (item: MenuItem) => void; label: string; id?: string; kind?: 'menu' | 'listbox';
  value?: string; active?: number; onActive?: (index: number) => void; takeFocus?: boolean; children?: ReactNode;
}) {
  const root = useRef<HTMLDivElement>(null);
  const initial = Math.max(0, items.findIndex(item => item.value === value && !item.disabled));
  const [cursor, setCursor] = useState(initial);
  const index = active ?? cursor;
  const focusItem = (index: number) => root.current?.querySelector<HTMLButtonElement>(`[data-index="${index}"]`)?.focus({preventScroll: true});
  useLayoutEffect(() => {
    if (takeFocus) {
      const selected = items.findIndex(item => item.value === value && !item.disabled);
      if (selected < 0) focusItem(items.findIndex(item => !item.disabled));
      else focusItem(selected);
    }
  // The opening selection is established once. Streaming updates must not steal focus.
  }, []);
  useLayoutEffect(() => {
    const item = root.current?.querySelector<HTMLElement>(`[data-index="${index}"]`);
    const viewport = root.current?.closest('.overlay-panel, .command-results');
    if (!item || !viewport) return;
    const bounds = item.getBoundingClientRect();
    const view = viewport.getBoundingClientRect();
    if (bounds.bottom > view.bottom) viewport.scrollTop += bounds.bottom - view.bottom + 5;
    else if (bounds.top < view.top) viewport.scrollTop += bounds.top - view.top - 5;
  }, [index, items.length]);

  function highlight(next: number) {
    setCursor(next);
    onActive?.(next);
  }
  function navigate(event: KeyboardEvent<HTMLDivElement>) {
    if (event.nativeEvent.isComposing) return;
    const focused = Number((event.target as HTMLElement).dataset.index ?? index);
    const direction = event.key === 'ArrowUp' || event.key === 'End' ? -1 : 1;
    if (!['ArrowUp', 'ArrowDown', 'Home', 'End'].includes(event.key)) return;
    event.preventDefault();
    const next = nextMenuIndex(items, event.key === 'Home' || event.key === 'End' ? -1 : focused, direction);
    if (next >= 0) {highlight(next); focusItem(next);}
  }

  return <div ref={root} id={id} role={kind} aria-label={label} className="overlay-items" onKeyDown={navigate}>
    {children}
    {items.map((item, i) => <button key={item.value} type="button" role={kind === 'listbox' ? 'option' : 'menuitem'}
      id={id ? `${id}-${i}` : undefined} data-index={i} data-current={index === i || undefined}
      data-danger={item.danger || undefined} aria-selected={kind === 'listbox' ? (value === undefined ? index === i : value === item.value) : undefined}
      disabled={item.disabled} tabIndex={index === i || !takeFocus && index < 0 && i === 0 ? 0 : -1}
      onFocus={() => highlight(i)} onMouseEnter={() => {if (!item.disabled) highlight(i);}}
      onMouseDown={event => {if (!takeFocus) event.preventDefault();}} onClick={() => choose(item)}>
      {item.icon && <span className="overlay-icon" aria-hidden="true">{item.icon}</span>}
      <span className="overlay-item-text"><span>{item.label}</span>{item.detail && <small>{item.detail}</small>}</span>
      {value === item.value && <Check size={15} className="overlay-tick" aria-hidden="true"/>}
    </button>)}
  </div>;
}

type Trigger = {label: string; trigger: ReactNode; side?: Side; alignEnd?: boolean; className?: string; disabled?: boolean};

export function DropdownMenu({label, trigger, items, side, alignEnd, className = '', disabled}: Trigger & {items: MenuItem[]}) {
  const [open, setOpen] = useState(false);
  const anchor = useRef<HTMLButtonElement>(null);
  const id = useId();
  const close = (restore: boolean) => {setOpen(false); if (restore) anchor.current?.focus();};
  return <span className={`overlay-control ${className}`}>
    <button ref={anchor} type="button" className="overlay-trigger" title={label} aria-label={label} aria-haspopup="menu"
      aria-controls={open ? id : undefined} aria-expanded={open} disabled={disabled} onClick={() => setOpen(!open)}
      onKeyDown={event => {if (!open && !event.nativeEvent.isComposing && ['ArrowUp', 'ArrowDown'].includes(event.key)) {
        event.preventDefault(); setOpen(true);
      }}}>{trigger}</button>
    {open && <Popover anchor={anchor} side={side} alignEnd={alignEnd} close={close}>
      <MenuItems id={id} items={items} label={label} choose={item => {close(true); item.run?.();}}/>
    </Popover>}
  </span>;
}

export function SelectMenu({label, value, options, onChange, disabled, name, required, className = '', side, icon}: {
  label: string; value?: string; options: MenuItem[]; onChange?: (value: string) => void; disabled?: boolean;
  name?: string; required?: boolean; className?: string; side?: Side; icon?: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const [initial, setInitial] = useState(options[0]?.value ?? '');
  const anchor = useRef<HTMLButtonElement>(null);
  const id = useId();
  const selected = value ?? initial;
  const item = options.find(option => option.value === selected);
  const close = (restore: boolean) => {setOpen(false); if (restore) anchor.current?.focus();};
  return <span className={`overlay-control select-control ${className}`}>
    {name && (required ? <input className="select-form-value" tabIndex={-1} aria-hidden="true" name={name} value={selected}
      required disabled={disabled} onChange={() => {}} onInvalid={event => {
        event.preventDefault(); anchor.current?.focus(); setOpen(true);
      }}/> : <input type="hidden" name={name} value={selected} disabled={disabled}/>)}
    <button ref={anchor} type="button" role="combobox" className="overlay-trigger" aria-label={label} title={label}
      aria-haspopup="listbox" aria-required={required || undefined} aria-expanded={open && !disabled}
      aria-controls={open && !disabled ? id : undefined} disabled={disabled}
      onClick={() => setOpen(!open)} onKeyDown={event => {
        if (!open && !event.nativeEvent.isComposing && ['ArrowUp', 'ArrowDown'].includes(event.key)) {
          event.preventDefault(); setOpen(true);
        }
      }}>{icon ?? item?.icon}<span className="select-label">{item?.label ?? (selected || '请选择')}</span><ChevronDown size={13}/></button>
    {open && !disabled && <Popover anchor={anchor} side={side} close={close}>
      <MenuItems items={options} kind="listbox" label={label} id={id} value={selected} choose={choice => {
        setInitial(choice.value); onChange?.(choice.value); close(true);
      }}/>
    </Popover>}
  </span>;
}

export function InfoPopover({label, trigger, side, alignEnd, className = '', children}: Trigger & {children: ReactNode}) {
  const [open, setOpen] = useState(false);
  const anchor = useRef<HTMLButtonElement>(null);
  const id = useId();
  const close = (restore: boolean) => {setOpen(false); if (restore) anchor.current?.focus();};
  return <span className={`overlay-control ${className}`}>
    <button ref={anchor} className="overlay-trigger" type="button" aria-label={label} title={label}
      aria-expanded={open} aria-controls={open ? id : undefined} onClick={() => setOpen(!open)}>{trigger}</button>
    {open && <Popover anchor={anchor} side={side} alignEnd={alignEnd} close={close} className="overlay-information">
      <div id={id} aria-label={label} onClick={event => {
        if (event.target instanceof Element && event.target.closest('button:not(:disabled)')) close(true);
      }}>{children}</div>
    </Popover>}
  </span>;
}

export function useDialogFocus(cancel: () => void, initial = 'button') {
  const panel = useRef<HTMLElement>(null);
  const dismiss = useRef(cancel);
  dismiss.current = cancel;
  useLayoutEffect(() => {
    const previous = document.activeElement;
    const root = panel.current!;
    // Ctrl+K can open above an existing slash or mention popover. Esc belongs to the top layer.
    openLayers.push(root);
    root.querySelector<HTMLElement>(initial)?.focus({preventScroll: true});
    function keydown(event: globalThis.KeyboardEvent) {
      if (openLayers.at(-1) !== root || event.isComposing || event.keyCode === 229) return;
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopImmediatePropagation();
        dismiss.current();
      } else if (event.key === 'Tab') {
        event.preventDefault();
        // The palette changes its selected result (and tab stop) with every keystroke.
        const stops = [...root.querySelectorAll<HTMLButtonElement | HTMLInputElement>('button:not(:disabled), input:not(:disabled)')]
          .filter(element => element.tabIndex >= 0);
        const current = stops.findIndex(element => element === document.activeElement);
        stops[nextMenuIndex(stops, current, event.shiftKey ? -1 : 1)]?.focus();
      }
    }
    window.addEventListener('keydown', keydown, true);
    return () => {
      window.removeEventListener('keydown', keydown, true);
      openLayers.splice(openLayers.lastIndexOf(root), 1);
      if (previous instanceof HTMLElement && previous.isConnected &&
          (root.contains(document.activeElement) || document.activeElement === document.body)) {
        previous.focus({preventScroll: true});
      }
    };
  }, [initial]);
  return panel;
}

export function ConfirmDialog({message, cancel, confirm, title = '确认删除', action = '删除'}: {
  message: string; cancel: () => void; confirm: () => void; title?: string; action?: string;
}) {
  const panel = useDialogFocus(cancel);
  const id = useId();
  return createPortal(<div className="modal-backdrop confirm-backdrop" onMouseDown={event => {
    if (event.currentTarget === event.target) cancel();
  }}>
    <section className="modal confirm-modal" ref={panel} role="alertdialog" aria-modal="true" aria-labelledby={id}>
      <header className="modal-header"><h2 id={id}>{title}</h2></header>
      <p>{message}</p>
      <footer className="modal-actions">
        <button type="button" className="secondary-button" onClick={cancel}>取消</button>
        <button type="button" className={`secondary-button ${action === '删除' ? 'danger-action' : ''}`} onClick={confirm}>{action}</button>
      </footer>
    </section>
  </div>, document.body);
}

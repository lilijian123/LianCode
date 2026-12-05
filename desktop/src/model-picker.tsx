import {useId, useLayoutEffect, useRef, useState} from 'react';
import type {KeyboardEvent} from 'react';
import {Brain, Check, ChevronDown, Code2, Image, Search, Wrench} from 'lucide-react';
import {Popover} from './overlays';
import {nextMenuIndex} from './overlay-data';
import {filterModelGroups, modelSearchVisible} from './model-picker-data';
import type {PickerGroup, PickerModel} from './model-picker-data';
import {modelPricing} from './model-metadata';
import './model-picker.css';

const label = '当前对话使用的模型';
const contextCount = new Intl.NumberFormat('en', {notation: 'compact', maximumFractionDigits: 1});

export function ModelPicker({groups, value, disabled, onChange, onOpen}: {
  groups: PickerGroup[]; value: string; disabled?: boolean; onChange: (key: string) => void; onOpen: () => void;
}) {
  const anchor = useRef<HTMLButtonElement>(null);
  const search = useRef<HTMLInputElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const id = useId();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [cursor, setCursor] = useState(0);
  const models = groups.flatMap(group => group.models);
  const selected = models.find(model => model.key === value);
  const searchable = modelSearchVisible(groups);
  const matching = query ? filterModelGroups(groups, query) : groups;
  const options = matching.flatMap(group => group.models);
  const indices = new Map(options.map((model, index) => [model.key, index]));
  const active = Math.min(cursor, options.length - 1);
  const activeId = active >= 0 ? `${id}-${active}` : undefined;
  const shown = open && !disabled;

  useLayoutEffect(() => {
    if (shown) (search.current ?? list.current)?.focus({preventScroll: true});
  }, [shown]);

  useLayoutEffect(() => {
    if (shown && activeId) document.getElementById(activeId)?.scrollIntoView({block: 'nearest'});
  }, [shown, activeId, query]);

  function close(restore: boolean) {
    setOpen(false);
    if (restore) anchor.current?.focus();
  }

  function openMenu() {
    onOpen();
    setQuery('');
    setCursor(Math.max(0, models.findIndex(model => model.key === value)));
    setOpen(true);
  }

  function choose(model: PickerModel) {
    close(true);
    if (model.key !== value) onChange(model.key);
  }

  function navigate(event: KeyboardEvent) {
    if (event.nativeEvent.isComposing || event.keyCode === 229) return;
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      const next = nextMenuIndex(options.map(() => ({})), active, event.key === 'ArrowDown' ? 1 : -1);
      if (next >= 0) setCursor(next);
    } else if (event.key === 'Enter' || !searchable && event.key === ' ') {
      event.preventDefault();
      if (options[active]) choose(options[active]);
    }
  }

  return <span className="overlay-control model-select composer-model-picker">
    <button ref={anchor} type="button" role="combobox" className="overlay-trigger" aria-label={label}
      aria-haspopup="listbox" aria-expanded={shown} aria-controls={shown ? id : undefined} disabled={disabled}
      title={selected?.name ?? '选择模型'} onClick={() => shown ? close(false) : openMenu()} onKeyDown={event => {
        if (!shown && ['ArrowUp', 'ArrowDown'].includes(event.key) && !event.nativeEvent.isComposing) {
          event.preventDefault();
          openMenu();
        }
      }}><Code2 size={15}/><span className="select-label">{selected?.name ?? '选择模型'}</span><ChevronDown size={13}/></button>
    {shown && <Popover anchor={anchor} side="up" close={close} className="model-picker-panel">
      <div onKeyDown={navigate}>
        {searchable && <label className="model-picker-search"><Search size={14} aria-hidden="true"/>
          <input ref={search} role="combobox" aria-label="搜索模型" aria-expanded="true" aria-controls={id}
            aria-autocomplete="list" aria-activedescendant={activeId} placeholder="搜索模型…" value={query}
            onChange={event => {setQuery(event.target.value); setCursor(0);}}/>
        </label>}
        <div ref={list} id={id} role="listbox" aria-label={label} tabIndex={searchable ? undefined : 0}
          aria-activedescendant={searchable ? undefined : activeId}>
          {matching.map((group, groupIndex) => <div key={group.id} role="group" className="overlay-items"
            aria-labelledby={`${id}-group-${groupIndex}`}>
            <div id={`${id}-group-${groupIndex}`} className="model-picker-group">{group.label}</div>
            {group.models.map(model => {
              const index = indices.get(model.key);
              const details = [model.context_tokens && contextCount.format(model.context_tokens),
                model.tool_calling && '支持工具', modelPricing(model)].filter(Boolean).join(' · ');
              return <button key={model.key} type="button" role="option" id={`${id}-${index}`} tabIndex={-1}
                aria-selected={model.key === value} data-current={index === active || undefined}
                onMouseMove={() => setCursor(index ?? 0)} onMouseDown={event => event.preventDefault()}
                onClick={() => choose(model)}>
                <span className="overlay-item-text">
                  <span className="model-picker-row">
                    <span className="select-label" title={model.name}>{model.name}</span>
                    {model.reasoning && <span title="支持推理"><Brain size={13} aria-label="支持推理"/></span>}
                    {model.vision && <span title="支持视觉"><Image size={13} aria-label="支持视觉"/></span>}
                    {model.tool_calling && <span title="支持工具"><Wrench size={12} aria-label="支持工具"/></span>}
                    {model.isDefault && <small>默认</small>}
                  </span>
                  {details && <small title={details}>{details}</small>}
                </span>
                {model.key === value && <Check size={15} className="overlay-tick" aria-hidden="true"/>}
              </button>;
            })}
          </div>)}
        </div>
        {!options.length && <p className="overlay-note model-picker-empty" role="status">没有匹配的模型</p>}
      </div>
    </Popover>}
  </span>;
}

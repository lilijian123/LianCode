import {useState} from 'react';
import {createPortal} from 'react-dom';
import {MenuItems} from './overlays';
import {Search, X} from 'lucide-react';
import {mentionKey} from './composer-context';
import {paletteMatches} from './workbench-shortcuts';

export type Command = {id: string; label: string; detail?: string; run: () => void};

export function CommandPalette({commands, close}: {commands: Command[]; close: () => void}) {
  const [query, setQuery] = useState('');
  const [index, setIndex] = useState(0);
  const results = paletteMatches(commands, query);
  const selected = Math.min(index, results.length - 1);


  function run(item: Command) {
    close();
    item.run();
  }

  return createPortal(<div className="modal-backdrop" onMouseDown={event => {if (event.target === event.currentTarget) close();}}>
    <section className="modal session-picker" role="dialog" aria-modal="true" aria-labelledby="palette-title">
      <header className="modal-header"><h2 id="palette-title">命令面板</h2>
        <button className="icon-button" aria-label="关闭命令面板" onClick={close}><X size={19}/></button></header>
      <label className="search-box"><Search size={17}/>
        <input autoFocus role="combobox" aria-label="搜索命令" placeholder="搜索项目、对话、模型或指令"
          aria-expanded="true" aria-controls="command-result" aria-autocomplete="list"
          aria-activedescendant={selected < 0 ? undefined : `command-result-${selected}`}
          value={query} onChange={event => {setQuery(event.target.value); setIndex(0);}}
          onKeyDown={event => {
            if (event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) return;
            if (event.key === 'Tab' && !event.shiftKey && selected >= 0) {
              event.preventDefault();
              document.getElementById(`command-result-${selected}`)?.focus();
              return;
            }
            const result = mentionKey(event.key, selected, results.length);
            if (!result) return;
            event.preventDefault();
            if (result.action === 'close') close();
            if (result.action === 'move') setIndex(result.index);
            if (result.action === 'insert') run(results[result.index]);
          }}/></label>
      <div className="command-results">
        <MenuItems label="可用命令" id="command-result" kind="listbox" takeFocus={false} active={selected} onActive={setIndex}
          items={results.map(item => ({value: item.id, label: item.label, detail: item.detail, run: item.run}))}
          choose={item => {close(); item.run?.();}}>
          {!results.length && <p className="overlay-note">没有匹配的命令。</p>}
        </MenuItems>
      </div>
    </section>
  </div>, document.body);
}

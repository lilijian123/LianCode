import {useEffect, useRef, useState} from 'react';
import type {MouseEvent, PointerEvent} from 'react';
import {invoke} from '@tauri-apps/api/core';
import {getCurrentWindow} from '@tauri-apps/api/window';
import {Copy, Minus, Square, X} from 'lucide-react';
import './titlebar.css';

const windows = navigator.userAgent.includes('Windows');

export function Titlebar() {
  const [windowState] = useState(() => getCurrentWindow());
  const [maximized, setMaximized] = useState(false);
  const [snapHover, setSnapHover] = useState(false);
  const [error, setError] = useState('');
  const threshold = useRef<[number, number]>([4, 4]);
  const drag = useRef<{x: number; y: number} | null>(null);

  function run(action: () => Promise<unknown>) {
    void action().catch(reason => setError(String(reason)));
  }

  useEffect(() => {
    let alive = true;
    const refresh = () => windowState.isMaximized().then(value => {if (alive) setMaximized(value);});
    run(refresh);
    const listeners = [windowState.onResized(() => run(refresh))];
    if (windows) {
      run(async () => {threshold.current = await invoke<[number, number]>('window_drag_threshold');});
      listeners.push(
        windowState.listen('tauri-frame://snap/mouseenter', () => {
          run(async () => setSnapHover(await invoke<boolean>('snap_button_owner')));
        }),
        windowState.listen('tauri-frame://snap/mouseleave', () => setSnapHover(false)),
        windowState.listen('tauri-frame://snap/click', () => {
          run(async () => {if (await invoke<boolean>('snap_button_owner')) await windowState.toggleMaximize();});
        }),
      );
    }
    return () => {
      alive = false;
      listeners.forEach(listener => void listener.then(unlisten => unlisten()).catch(console.error));
    };
  }, [windowState]);

  function move(event: PointerEvent<HTMLElement>) {
    if (!drag.current || !(event.buttons & 1)) return;
    const [x, y] = threshold.current;
    if (Math.abs(event.screenX - drag.current.x) * devicePixelRatio < x &&
        Math.abs(event.screenY - drag.current.y) * devicePixelRatio < y) return;
    drag.current = null;
    event.currentTarget.releasePointerCapture(event.pointerId);
    run(() => invoke('begin_window_drag'));
  }

  const dragHandlers = {
    onPointerDown: (event: PointerEvent<HTMLDivElement>) => {
      if (!windows || event.button !== 0) return;
      drag.current = {x: event.screenX, y: event.screenY};
      event.currentTarget.setPointerCapture(event.pointerId);
    },
    onPointerMove: move,
    onLostPointerCapture: () => {drag.current = null;},
    onMouseDown: (event: MouseEvent<HTMLDivElement>) => {if (windows) event.stopPropagation();},
    onDoubleClick: () => {if (windows) run(() => windowState.toggleMaximize());},
  };

  return <header className="window-titlebar" aria-label="窗口标题栏" data-tauri-frame-tb="">
    <div className="window-titlebar-left" data-tauri-drag-region="" {...dragHandlers}/>
    <div className="window-titlebar-drag" data-tauri-drag-region="" {...dragHandlers}>
      {error && <span role="alert">{error}</span>}
    </div>
    <div className="window-titlebar-controls">
      <button type="button" aria-label="最小化" title="最小化" onClick={() => run(() => windowState.minimize())}><Minus size={14}/></button>
      <button id="frame-tb-maximize" type="button" aria-label={maximized ? '还原' : '最大化'}
        data-snap-hover={snapHover} onClick={() => run(() => windowState.toggleMaximize())}>
        {maximized ? <Copy size={12}/> : <Square size={12}/>}
      </button>
      <button type="button" className="window-titlebar-close" aria-label="关闭窗口" title="关闭窗口"
        onClick={() => run(() => windowState.close())}><X size={15}/></button>
    </div>
  </header>;
}

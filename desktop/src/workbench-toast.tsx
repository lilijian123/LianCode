import {useCallback, useEffect, useRef, useState} from 'react';
import {Check, X} from 'lucide-react';

type Notice = {id: number; text: string};
const lifetime = 3800;

export function useWorkbenchToast() {
  const [notices, setNotices] = useState<Notice[]>([]);
  const next = useRef(0);
  const notify = useCallback((text: string) => {
    const notice = {id: ++next.current, text};
    setNotices(queue => [...queue.slice(-3), notice]);
  }, []);
  const dismiss = useCallback((id: number) => setNotices(queue => queue.filter(notice => notice.id !== id)), []);
  return {notices, notify, dismiss};
}

function Toast({notice, dismiss}: {notice: Notice; dismiss: (id: number) => void}) {
  useEffect(() => {
    const timer = window.setTimeout(() => dismiss(notice.id), lifetime);
    return () => window.clearTimeout(timer);
  }, [notice, dismiss]);
  return <div className="workbench-toast" style={{animationDuration: `${lifetime}ms`}}>
    <span role="status"><Check size={15} aria-hidden="true"/>{notice.text}</span>
    <button type="button" className="icon-button" aria-label="关闭通知" onClick={() => dismiss(notice.id)}><X size={14}/></button>
  </div>;
}

export function WorkbenchToasts({notices, dismiss}: {notices: Notice[]; dismiss: (id: number) => void}) {
  return <div className="workbench-toasts" aria-label="操作通知">
    {notices.map(notice => <Toast key={notice.id} notice={notice} dismiss={dismiss}/>)}
  </div>;
}

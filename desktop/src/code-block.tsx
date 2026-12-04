import {isValidElement, useState} from 'react';
import type {ReactNode} from 'react';
import {Copy, FileCode} from 'lucide-react';

export function CodeBlock({children, openFile}: {
  children: ReactNode; openFile?: (path: string) => void;
}) {
  const [copied, setCopied] = useState('');
  const code = isValidElement<{children?: ReactNode; className?: string; 'data-workspace-path'?: string}>(children)
    ? children.props : undefined;
  const language = /(?:^|\s)language-([^\s]+)/.exec(code?.className ?? '')?.[1] ?? '文本';
  const path = code?.['data-workspace-path'];
  return <div className="chat-code">
    <header><span>{language}</span>{path && <code title={path}>{path}</code>}
      {path && openFile && <button type="button" className="icon-button" title="在工作区打开对应文件"
        aria-label="在工作区打开对应文件" onClick={() => openFile(path)}><FileCode size={15}/></button>}
      <button type="button" className="icon-button" title={copied || '复制代码'} aria-label={copied || '复制代码'}
        onClick={() => void navigator.clipboard.writeText(String(code?.children ?? '').replace(/\n$/, ''))
          .then(() => setCopied('已复制'), () => setCopied('复制失败'))}><Copy size={15}/></button>
    </header>
    <pre>{children}</pre>
  </div>;
}

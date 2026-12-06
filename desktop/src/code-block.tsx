import {isValidElement, useState} from 'react';
import type {ReactNode} from 'react';
import {Copy, FileCode} from 'lucide-react';

export function CodeBlock({children, openFile, onCopied}: {
  children: ReactNode; openFile?: (path: string) => void; onCopied: () => void;
}) {
  const [copyFailed, setCopyFailed] = useState(false);
  const code = isValidElement<{children?: ReactNode; className?: string; 'data-workspace-path'?: string}>(children)
    ? children.props : undefined;
  const language = /(?:^|\s)language-([^\s]+)/.exec(code?.className ?? '')?.[1] ?? '文本';
  const path = code?.['data-workspace-path'];
  return <div className="chat-code">
    <header><span>{language}</span>{path && <code title={path}>{path}</code>}
      {path && openFile && <button type="button" className="icon-button" title="在工作区打开对应文件"
        aria-label="在工作区打开对应文件" onClick={() => openFile(path)}><FileCode size={15}/></button>}
      <button type="button" className="icon-button" title={copyFailed ? '复制失败' : '复制代码'} aria-label="复制代码"
        onClick={() => void navigator.clipboard.writeText(String(code?.children ?? '').replace(/\n$/, ''))
          .then(() => {setCopyFailed(false); onCopied();}, () => setCopyFailed(true))}><Copy size={15}/></button>
      {copyFailed && <small role="status">复制失败</small>}
    </header>
    <pre>{children}</pre>
  </div>;
}

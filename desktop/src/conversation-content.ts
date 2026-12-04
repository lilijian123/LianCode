type CodeNode = {
  type?: string;
  lang?: string;
  meta?: string;
  data?: {hProperties?: Record<string, unknown>};
  children?: CodeNode[];
};

export function codeReferences() {
  return function visit(node: CodeNode) {
    if (node.type === 'code') {
      const language = node.lang ?? '';
      const filename = /^(?:file|filename|path|title)=(?:"([^"]+)"|'([^']+)'|(\S+))/.exec(node.meta ?? '');
      const label = filename?.slice(1).find(Boolean) || (node.meta ?? '').trim() ||
        (language.includes(':') ? language.slice(language.indexOf(':') + 1) : /[/.]/.test(language) ? language : '');
      if (label && /[/.]/.test(label) && !/^(?:[\\/]|[a-zA-Z]:)/.test(label) && !label.split(/[\\/]/).includes('..')) {
        node.data ??= {};
        node.data.hProperties = {...node.data.hProperties, 'data-workspace-path': label};
        if (language.includes(':')) node.lang = language.split(':', 1)[0];
        else if (label === language) node.lang = language.split('.').at(-1);
      }
    }
    node.children?.forEach(visit);
  };
}

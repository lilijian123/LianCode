import type {Approval} from './session';

export type Reference = {kind: 'file' | 'directory' | 'diff' | 'output'; name: string};
export type Attachment = Reference | {kind: 'text' | 'image'; name: string; data: string};
export type Mention = {start: number; end: number; query: string};
export const attachmentLimit = 8;
export const imageLimit = 4 * 1024 * 1024;

export function mentionAt(prompt: string, caret: number): Mention | null {
  const match = /(?:^|[^a-zA-Z0-9_.+@-])@([^@\r\n]*)$/.exec(prompt.slice(0, caret));
  return match ? {start: caret - match[1].length - 1, end: caret, query: match[1]} : null;
}

export function mentionKey(key: string, index: number, count: number) {
  if (key === 'Escape') return {action: 'close' as const};
  if (!count) return;
  if (key === 'Enter') return {action: 'insert' as const, index: Math.min(index, count - 1)};
  if (key === 'ArrowDown' || key === 'ArrowUp') {
    return {action: 'move' as const, index: (index + count + (key === 'ArrowDown' ? 1 : -1)) % count};
  }
}

export function replaceMention(prompt: string, mention: Mention, attachment: Reference) {
  return {prompt: prompt.slice(0, mention.start) + prompt.slice(mention.end), caret: mention.start, attachment};
}

export function attachmentKind(file: Pick<File, 'name' | 'type' | 'size'>, vision: boolean) {
  if (file.type.startsWith('image/')) {
    if (!vision) return {error: '当前模型未启用视觉，不支持图片。请切换到支持图片的模型。'};
    if (!['image/png', 'image/jpeg', 'image/webp', 'image/gif'].includes(file.type)) {
      return {error: '图片格式仅支持 PNG、JPEG、WebP 和 GIF。'};
    }
    return file.size > imageLimit ? {error: '单张图片最多 4 MiB。'} : {kind: 'image' as const};
  }
  return file.size > 64 * 1024 ? {error: '拖入的文本文件最多 64 KiB。'} : {kind: 'text' as const};
}

export function officePreviewAttachment(file: {path: string; content: string; truncated: boolean}, existing: Attachment[]): Attachment {
  if (!file.content.trim()) throw new Error('没有可引用的正文。');
  if (file.truncated) throw new Error('预览不完整，请手动选择需要的片段。');
  if (new TextEncoder().encode(file.content).length > 64 * 1024) {
    throw new Error('正文超过 64 KiB，请手动选择需要的片段。');
  }
  const name = file.path.split(/[\\/]/).at(-1) + ' · 正文';
  if (existing.some(item => item.kind === 'text' && item.name === name)) {
    throw new Error('同名正文已在草稿中。更换版本请先移除旧正文。');
  }
  if (existing.length >= attachmentLimit) throw new Error('每条消息最多附加 8 项上下文。');
  return {kind: 'text', name, data: file.content};
}

export function approvalRejection(approval: Approval, input: string) {
  const feedback = input.trim();
  return feedback ? {op: 'approve', approval_id: approval.approval_id, allow: false, feedback} : null;
}

export function approvalDiffExcerpt(lines: string[]) {
  const change = lines.findIndex(line => /^[+-]/.test(line) && !/^(\+\+\+|---) /.test(line));
  const start = Math.max(0, change - 2);
  return lines.slice(start, start + 6);
}

import type {Attachment} from './composer-context';
import type {TaskTemplate} from './everyday-tasks';

export type Draft = {
  prompt: string;
  attachments: Attachment[];
  model?: string;
  template?: TaskTemplate;
  reading?: boolean;
  error?: string;
};

export type Drafts = ReadonlyMap<string, Draft>;
export const emptyDraft: Draft = {prompt: '', attachments: []};

// Keep bytes in this window's memory only. Each project also owns a distinct new-chat draft.
export function draftKey(project: string, task: number | null) {
  return JSON.stringify([project, task]);
}

export function reviseDraft(drafts: Drafts, key: string, revise: (draft: Draft) => Draft): Drafts {
  const draft = revise(drafts.get(key) ?? emptyDraft);
  const next = new Map(drafts);
  if (draft.prompt || draft.attachments.length || draft.model || draft.reading || draft.error) next.set(key, draft);
  else next.delete(key);
  return next;
}

export function transferDraft(drafts: Drafts, from: string, to: string, action: 'create' | 'bind' | 'move', model?: string) {
  const draft = drafts.get(from);
  if (!draft || from === to) return {drafts, reason: 'empty'} as const;
  if (drafts.has(to)) return {drafts, reason: 'occupied'} as const;
  if (action === 'bind' && draft.attachments.some(item => !('data' in item))) {
    return {drafts, reason: 'scoped'} as const;
  }
  const next = new Map(drafts);
  next.delete(from);
  // A moved conversation retains its own terminal output, but not paths relative to another root.
  next.set(to, action === 'move' ? {...draft,
    attachments: draft.attachments.filter(item => 'data' in item || item.kind === 'output')} : model ? {...draft, model: draft.model ?? model} : draft);
  return {drafts: next, reason: 'moved'} as const;
}

export type Selection = {project: string; task: number | null; action?: 'bind' | 'clear'};

// Never start a second write before the first settles. Only the most recent waiting click matters.
export class SelectionQueue {
  private queued?: Selection;
  private writing = false;

  get busy() {return this.writing;}

  async submit(target: Selection, save: (target: Selection) => Promise<void>) {
    if (this.writing) {
      this.queued = target;
      return;
    }
    this.writing = true;
    const saved: Selection[] = [];
    try {
      do {
        this.queued = undefined;
        try {
          await save(target);
          saved.push(target);
        } catch (error) {
          if (!this.queued) return {saved, failed: {target, error}};
        }
        if (this.queued) target = this.queued;
      } while (this.queued);
      return {saved, failed: null};
    } finally {
      this.writing = false;
    }
  }
}

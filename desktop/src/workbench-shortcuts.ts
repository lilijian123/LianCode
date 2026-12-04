type HistoryCursor = {index: number; draft: string};

export function historyStep(prompts: string[], cursor: HistoryCursor | null, input: string, direction: -1 | 1) {
  if (!prompts.length || (!cursor && direction > 0)) return null;
  const index = Math.max(0, (cursor?.index ?? prompts.length) + direction);
  const draft = cursor?.draft ?? input;
  return index >= prompts.length ? {text: draft, cursor: null} : {text: prompts[index], cursor: {index, draft}};
}

export function paletteMatches<T extends {label: string; detail?: string}>(items: T[], query: string) {
  const words = query.trim().toLowerCase().split(/\s+/);
  return items.filter(item => words.every(word => `${item.label} ${item.detail ?? ''}`.toLowerCase().includes(word)));
}

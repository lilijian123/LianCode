export type Anchor = {left: number; right: number; top: number; bottom: number};
export type Side = 'up' | 'down';

export function overlayPosition(anchor: Anchor, width: number, height: number, viewportWidth: number,
  viewportHeight: number, preferred: Side, alignEnd = false, gap = 6) {
  const margin = 8;
  const topEdge = Math.min(anchor.top - gap, viewportHeight - margin);
  const bottomEdge = Math.max(anchor.bottom + gap, margin);
  const space = {up: topEdge - margin, down: viewportHeight - bottomEdge - margin};
  const opposite = preferred === 'up' ? 'down' : 'up';
  const side = space[preferred] >= height || space[preferred] >= space[opposite] ? preferred : opposite;
  const maxHeight = Math.max(0, space[side]);
  const maxWidth = Math.max(0, viewportWidth - 2 * margin);
  const fitWidth = Math.min(width, maxWidth);
  const fitHeight = Math.min(height, maxHeight);
  const horizontal = alignEnd ? anchor.right - fitWidth : anchor.left;
  return {side, maxWidth, maxHeight,
    left: Math.max(margin, Math.min(horizontal, viewportWidth - margin - fitWidth)),
    top: side === 'up' ? topEdge - fitHeight : bottomEdge};
}

export function nextMenuIndex(items: {disabled?: boolean}[], index: number, direction: 1 | -1) {
  const start = index < 0 && direction === -1 ? 0 : index;
  for (let step = 1; step <= items.length; step++) {
    const candidate = (start + direction * step + items.length) % items.length;
    if (!items[candidate].disabled) return candidate;
  }
  return -1;
}

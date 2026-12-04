import assert from 'node:assert/strict';
import test from 'node:test';
import {historyStep, paletteMatches} from '../src/workbench-shortcuts.ts';

test('input history restores the draft after walking through older prompts', () => {
  const prompts = ['older', 'latest'];
  const up = historyStep(prompts, null, 'draft', -1);
  assert.equal(up.text, 'latest');
  const oldest = historyStep(prompts, up.cursor, up.text, -1);
  assert.equal(oldest.text, 'older');
  const next = historyStep(prompts, oldest.cursor, oldest.text, 1);
  assert.deepEqual(historyStep(prompts, next.cursor, next.text, 1), {text: 'draft', cursor: null});
  assert.equal(historyStep(prompts, null, 'draft', 1), null);
});

test('command search can combine an action and its target', () => {
  const rows = [{label: '切换项目', detail: 'Monorepo'}, {label: '切换模型', detail: 'DeepSeek'}];
  assert.deepEqual(paletteMatches(rows, '模型 deep'), [rows[1]]);
});

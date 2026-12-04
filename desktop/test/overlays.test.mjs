import assert from 'node:assert/strict';
import test from 'node:test';
import {overlayPosition, nextMenuIndex} from '../src/overlay-data.ts';

test('places composer menus above their trigger and flips near the top', () => {
  const bottom = overlayPosition({left: 500, right: 560, top: 510, bottom: 540}, 200, 100, 720, 560, 'up');
  assert.deepEqual({left: bottom.left, top: bottom.top, side: bottom.side}, {left: 500, top: 404, side: 'up'});
  const top = overlayPosition({left: 695, right: 715, top: 12, bottom: 32}, 200, 100, 720, 560, 'up');
  assert.equal(top.side, 'down');
  assert.equal(top.top, 38);
  assert.equal(top.left, 512);
});

test('keeps oversized menus within the viewport and exposes scroll space', () => {
  const rect = {left: 20, right: 60, top: 140, bottom: 166};
  const layout = overlayPosition(rect, 150, 400, 300, 320, 'down');
  assert.equal(layout.side, 'down');
  assert.equal(layout.maxHeight, 140);
  assert.equal(layout.top, 172);
});

test('scrolling an anchor past a viewport edge does not push its overlay offscreen', () => {
  const layout = overlayPosition({left: 10, right: 90, top: -60, bottom: -30}, 150, 270, 300, 320, 'up');
  assert.ok(layout.top >= 8);
  assert.ok(layout.top + Math.min(270, layout.maxHeight) <= 312);
});

test('keyboard navigation wraps and skips disabled options', () => {
  const choices = [{}, {disabled: true}, {}];
  assert.equal(nextMenuIndex(choices, 0, 1), 2);
  assert.equal(nextMenuIndex(choices, 2, 1), 0);
  assert.equal(nextMenuIndex(choices, 0, -1), 2);
  assert.equal(nextMenuIndex(choices, -1, -1), 2);
  assert.equal(nextMenuIndex([{disabled: true}], -1, 1), -1);
});

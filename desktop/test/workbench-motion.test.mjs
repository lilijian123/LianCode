import assert from 'node:assert/strict';
import test from 'node:test';
import {followingTail, tailStep} from '../src/workbench-motion.ts';

test('upward scrolling pauses follow and returning to the bottom resumes it', () => {
  assert.equal(followingTail(true, 100, 95, 5), false);
  assert.equal(followingTail(false, 100, 102, 30), false);
  assert.equal(followingTail(false, 102, 125, 7), true);
  assert.equal(followingTail(true, 100, 105, 300), true);
  assert.equal(followingTail(true, 100, 80, 0), true);
});

test('pending scroll events near the bottom do not override a keyboard pause', () => {
  assert.equal(followingTail(false, 100, 100, 0), false);
  assert.equal(followingTail(false, 100, 99, 1), false);
  assert.equal(followingTail(false, 99, 99, 5), false);
  assert.equal(followingTail(false, 99, 100, 0), true);
});

test('stream following eases toward the live target and settles exactly at the bottom', () => {
  assert.equal(tailStep(100, 101, false), 101);
  assert.equal(tailStep(100, 200, true), 200);
  let top = 100;
  for (let frame = 0; frame < 20; frame++) {
    const next = tailStep(top, 200, false);
    assert.ok(next >= top && next <= 200);
    top = next;
  }
  assert.equal(top, 200);
});

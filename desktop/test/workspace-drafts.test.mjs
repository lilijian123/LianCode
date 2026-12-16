import assert from 'node:assert/strict';
import test from 'node:test';
import {draftKey, reviseDraft, transferDraft, SelectionQueue} from '../src/workspace-drafts.ts';

const original = draftKey('alpha', null);
const free = draftKey('@free', null);
const file = {kind: 'text', name: '说明.txt', data: '内容'};
const sample = {prompt: '甲', model: 'choice', attachments: [file]};

test('new chats and existing conversations keep separate text, files and models', () => {
  let drafts = reviseDraft(new Map(), original, () => sample);
  const keys = [free, draftKey('alpha', 1), draftKey('alpha', 2), draftKey('beta', 1)];
  for (const [i, key] of keys.entries()) {
    drafts = reviseDraft(drafts, key, old => ({...old, prompt: String(i), model: 'model-' + i}));
  }
  assert.deepEqual(drafts.get(original), sample);
  keys.forEach((key, i) => assert.deepEqual(drafts.get(key), {prompt: String(i), model: 'model-' + i, attachments: []}));
  const updated = reviseDraft(drafts, free, () => ({prompt: '', attachments: []}));
  assert.equal(updated.has(free), false);
  assert.equal(drafts.get(free).prompt, '0');
});

test('a delayed attachment read lands on its original draft even after selection changes', () => {
  const drafts = reviseDraft(new Map(), free, old => ({...old, prompt: '乙'}));
  const result = reviseDraft(drafts, original, old => ({...old, attachments: [...old.attachments, file]}));
  assert.deepEqual(result.get(original).attachments, [file]);
  assert.deepEqual(result.get(free), {prompt: '乙', attachments: []});
});

test('explicit binding moves a portable draft only to an unoccupied project draft', () => {
  const source = new Map([[free, sample]]);
  const moved = transferDraft(source, free, original, 'bind');
  assert.equal(moved.reason, 'moved');
  assert.equal(moved.drafts.has(free), false);
  assert.deepEqual(moved.drafts.get(original), sample);
  assert.equal(source.has(free), true);
  const implicit = new Map([[free, {...sample, model: undefined}]]);
  assert.equal(transferDraft(implicit, free, original, 'bind', 'previous').drafts.get(original).model, 'previous');
  for (const existing of [{prompt: '已在编辑', attachments: []}, {prompt: '', attachments: [file]}, {prompt: '', model: 'own', attachments: []}]) {
    const both = new Map([[free, sample], [original, existing]]);
    const result = transferDraft(both, free, original, 'bind');
    assert.equal(result.reason, 'occupied');
    assert.equal(result.drafts, both);
  }
});

test('binding never reinterprets a previous directory, file, diff or output in another workspace', () => {
  for (const kind of ['file', 'directory', 'diff', 'output']) {
    const source = new Map([[free, {...sample, attachments: [{kind, name: '资料'}]}]]);
    const result = transferDraft(source, free, original, 'bind');
    assert.equal(result.reason, 'scoped');
    assert.equal(result.drafts, source);
  }
});

test('creating a task keeps its project references and new edits if submission fails', () => {
  const prompt = {...sample, attachments: [{kind: 'file', name: '资料.docx'}]};
  const task = draftKey('alpha', 7);
  const source = new Map([[original, prompt]]);
  const moved = transferDraft(source, original, task, 'create');
  assert.equal(moved.drafts.has(original), false);
  assert.deepEqual(moved.drafts.get(task), prompt);
});

test('moving a conversation keeps its own output and uploads, never stale relative paths', () => {
  const source = draftKey('alpha', 7);
  const destination = draftKey('beta', 7);
  const output = {kind: 'output', name: '当前输出'};
  const draft = {...sample, attachments: [file, output, {kind: 'file', name: '资料.docx'}, {kind: 'diff', name: '差异'}]};
  const result = transferDraft(new Map([[source, draft]]), source, destination, 'move');
  assert.equal(result.drafts.has(source), false);
  assert.deepEqual(result.drafts.get(destination), {...sample, attachments: [file, output]});
});

const a = {project: 'alpha', task: 1};
const b = {project: '@free', task: null};
const c = {project: 'beta', task: 3};

test('selection writes are serial, coalesce repeated clicks and return only after confirmation', async () => {
  const queue = new SelectionQueue();
  const writes = [];
  let release;
  const gate = new Promise(resolve => {release = resolve;});
  const save = async target => {writes.push(target); if (target === a) await gate;};
  const job = queue.submit(a, save);
  assert.equal(queue.busy, true);
  assert.equal(await queue.submit(b, save), undefined);
  assert.equal(await queue.submit(c, save), undefined);
  assert.deepEqual(writes, [a]);
  release();
  const result = await job;
  assert.deepEqual(writes, [a, c]);
  assert.deepEqual(result.saved, [a, c]);
  assert.equal(result.failed, null);
  assert.equal(queue.busy, false);
});

test('a rejected save changes nothing; retry can succeed', async () => {
  const queue = new SelectionQueue();
  const error = new Error('refused');
  const failed = await queue.submit(b, async () => {throw error;});
  assert.deepEqual(failed, {saved: [], failed: {target: b, error}});
  assert.equal(queue.busy, false);
  assert.deepEqual(await queue.submit(b, async () => {}), {saved: [b], failed: null});
});

test('a failed last click leaves the last successful server selection, not a phantom destination', async () => {
  const queue = new SelectionQueue();
  const failure = new Error('refused');
  const save = async target => {if (target === c) throw failure;};
  const job = queue.submit(a, save);
  queue.submit(c, save);
  assert.deepEqual(await job, {saved: [a], failed: {target: c, error: failure}});
});

test('an obsolete rejection does not hide the newer successful selection', async () => {
  const queue = new SelectionQueue();
  const save = async target => {if (target === a) throw new Error('old');};
  const job = queue.submit(a, save);
  queue.submit(b, save);
  assert.deepEqual(await job, {saved: [b], failed: null});
});

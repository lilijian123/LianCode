import assert from 'node:assert/strict';
import test from 'node:test';
import {approvalDiffExcerpt, approvalRejection, attachmentKind, mentionAt, mentionKey, officePreviewAttachment, replaceMention} from '../src/composer-context.ts';
import {mergeSessionFrame} from '../src/session.ts';

test('navigates mention options with arrows and inserts the selected reference on Enter', () => {
  const prompt = '请看看 @sr 里的实现';
  const mention = mentionAt(prompt, '请看看 @sr'.length);
  assert.deepEqual(mention, {start: 4, end: 7, query: 'sr'});
  let index = 0;
  index = mentionKey('ArrowDown', index, 3).index;
  index = mentionKey('ArrowUp', index, 3).index;
  index = mentionKey('ArrowUp', index, 3).index;
  const selected = mentionKey('Enter', index, 3);
  assert.deepEqual(selected, {action: 'insert', index: 2});
  const choice = {kind: 'file', name: 'src/session.ts'};
  assert.deepEqual(replaceMention(prompt, mention, choice),
    {prompt: '请看看  里的实现', caret: 4, attachment: choice});
  assert.equal(mentionAt('name@example.com', 16), null);
});

test('office follow-up includes only the displayed text, never a local path or the document bytes', () => {
  const preview = {path: '报告/周报.docx', content: '本周进度', truncated: false, office: {location: '/private/work/报告/周报.docx'}};
  const text = officePreviewAttachment(preview, []);
  assert.deepEqual(text, {kind: 'text', name: '周报.docx · 正文', data: '本周进度'});
  assert.throws(() => officePreviewAttachment(preview, [text]), /已在草稿/);
  assert.throws(() => officePreviewAttachment(preview, Array(8).fill({kind: 'file', name: 'A'})), /最多/);
  assert.throws(() => officePreviewAttachment({...preview, truncated: true}, []), /不完整/);
  assert.throws(() => officePreviewAttachment({...preview, content: '汉'.repeat(22000)}, []), /64 KiB/);
  assert.throws(() => officePreviewAttachment({...preview, content: '  '}, []), /没有/);
});

test('pasting a screenshot reports an unsupported model and allows a vision model', () => {
  const screenshot = {name: 'error.png', type: 'image/png', size: 512};
  assert.match(attachmentKind(screenshot, false).error, /不支持图片/);
  assert.deepEqual(attachmentKind(screenshot, true), {kind: 'image'});
  assert.match(attachmentKind({...screenshot, type: 'image/svg+xml'}, true).error, /格式/);
});

test('rejecting with feedback sends a single denial and keeps the session running after the receipt', () => {
  const approval = {approval_id: 'id', description: '执行命令'};
  const snapshot = {active: true, task: {id: 4}, messages: []};
  assert.equal(approvalRejection(approval, '   '), null);
  assert.deepEqual(approvalRejection(approval, '  先缩小影响范围  '),
    {op: 'approve', approval_id: 'id', allow: false, feedback: '先缩小影响范围'});
  const before = mergeSessionFrame(null, {from_seq: 0, snapshot: {...snapshot, event_seq: 1, approval},
    events: [{seq: 1, kind: 'transport_approval_requested', data: approval}]});
  const after = mergeSessionFrame(before, {from_seq: 1, snapshot: {...snapshot, event_seq: 2, approval: null},
    events: [{seq: 2, kind: 'transport_approval_decided', data: {allow: false, feedback: '先缩小影响范围'}}]});
  assert.equal(after.snapshot.approval, null);
  assert.equal(after.snapshot.active, true);
  assert.equal(after.events.at(-1).data.feedback, '先缩小影响范围');
});

test('keeps the first edited lines visible in the approval excerpt', () => {
  const lines = ['--- a/a', '+++ b/a', '@@ -1,4 +1,4 @@', ' one', ' two', ' three', '-old', '+new', ' more'];
  const excerpt = approvalDiffExcerpt(lines);
  assert.ok(excerpt.includes('-old'));
  assert.ok(excerpt.includes('+new'));
  assert.ok(excerpt.length <= 6);
  assert.deepEqual(approvalDiffExcerpt(['内容相同']), ['内容相同']);
});

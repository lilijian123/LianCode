import assert from 'node:assert/strict';
import test from 'node:test';

import {executionOutcome,  buildConversation, commandHints, mergeSessionFrame } from '../src/session.ts';

test('keeps reused tool IDs, arguments and live output with their own turn', () => {
  const messages = [{role: 'user', content: 'first'}, {role: 'user', content: 'next'}];
  const events = [
    {kind: 'run_started', data: {run: 1}},
    {kind: 'tool_started', run: 1, data: {id: 'same', name: 'read_file', arguments: {path: 'first.py'}}},
    {kind: 'tool_finished', run: 1, data: {id: 'same', name: 'read_file', status: 'completed', duration_ms: 42}},
    {kind: 'run_started', data: {run: 2}},
    {kind: 'tool_started', run: 2, data: {id: 'same', name: 'run_tests', arguments: {command: 'npm test'}}},
    {kind: 'tool_output', run: 2, data: {id: 'same', text: 'testing…'}},
  ].map((event, index) => ({...event, seq: index + 1}));
  const [first, next] = buildConversation(messages, events, true);
  assert.equal(first.tools.length, 1);
  assert.equal(first.tools[0].arguments.path, 'first.py');
  assert.equal(first.tools[0].duration, 42);
  assert.equal(next.tools.length, 1);
  assert.equal(next.tools[0].stream, 'testing…');
});

test('associates saved thinking and a live continuation with one turn and keeps branch anchors', () => {
  const messages = [
    {role: 'user', content: '检查项目'},
    {role: 'assistant', content: '', thinking: {text: '已找到', elapsed_ms: 100}},
    {role: 'user', content: '只检查', origin: 'steer'},
  ];
  const events = [
    {seq: 1, kind: 'run_started', data: {run: 2}},
    {seq: 2, kind: 'run_user_message', data: {run: 2, message: 5}},
    {seq: 3, kind: 'reasoning_delta', data: {text: '已找到', elapsed_ms: 100}},
    {seq: 4, kind: 'reasoning_end', data: {elapsed_ms: 100}},
    {seq: 5, kind: 'reasoning_delta', data: {text: '继续核对', elapsed_ms: 250}},
  ];
  const [turn] = buildConversation(messages, events, true, [5, 6, 7]);
  assert.equal(turn.userId, 5);
  assert.equal(turn.replyId, 6);
  assert.deepEqual(turn.steering, ['只检查']);
  assert.equal(turn.thinking, '已找到继续核对');
  assert.equal(turn.thinkingMs, 350);
  assert.equal(turn.thinkingLive, true);
});

test('binds a checkpoint to its user message even after internal steering messages', () => {
  const messages = [
    {role: 'user', content: '第一轮'},
    {role: 'user', content: '内部继续条件'},
    {role: 'assistant', content: '第一轮完成'},
    {role: 'user', content: '第二轮'},
    {role: 'assistant', content: '已编辑'},
  ];
  const events = [
    {seq: 1, kind: 'run_started', data: {run: 11, model: 'primary'}},
    {seq: 2, kind: 'run_user_message', data: {run: 11, message: 101}},
    {seq: 3, kind: 'run_started', data: {run: 12, model: 'primary'}},
    {seq: 4, kind: 'run_user_message', data: {run: 12, message: 104}},
    {seq: 5, kind: 'model_fallback', data: {model: 'backup'}},
    {seq: 6, kind: 'round_checkpoint', data: {run: 12}},
  ];
  const ids = [101, 102, 103, 104, 105];
  const turns = buildConversation(messages, events, false, ids);
  assert.deepEqual(turns.map(turn => turn.checkpoint), [undefined, undefined, 12]);
  assert.equal(turns[2].model, 'backup');
  const restored = buildConversation(messages, [...events, {seq: 7, kind: 'rollback_applied', data: {run: 12}}], false, ids);
  assert.equal(restored[2].checkpoint, undefined);
  assert.equal(restored[2].reverted, true);
  const expired = buildConversation(messages, [...events, {seq: 7, kind: 'round_checkpoint_expired', data: {run: 12}}], false, ids);
  assert.equal(expired[2].checkpoint, undefined);
  assert.equal(expired[2].reverted, undefined);
});

test('accepts ordered reconnect events once even when events for other tasks create sequence gaps', () => {
  const snapshot = {task: {id: 4, title: '测试', project: 'test'}, active: true, messages: [], approval: null};
  const first = {seq: 2, kind: 'text', data: '第一段'};
  const second = {seq: 7, kind: 'text', data: '第二段'};
  const before = mergeSessionFrame(null, {from_seq: 0, snapshot: {...snapshot, event_seq: 2}, events: [first]});
  const reconnect = {from_seq: 0, snapshot: {...snapshot, active: false, event_seq: 7}, events: [first, second]};
  const after = mergeSessionFrame(before, reconnect);
  assert.deepEqual(after.events.map(event => event.seq), [2, 7]);
  assert.strictEqual(mergeSessionFrame(after, reconnect), after);
  assert.throws(() => mergeSessionFrame(before, {...reconnect, from_seq: 4, events: [second]}));
});

test('stream deltas retain history, append message rows once and recover from a full snapshot', () => {
  const original = {task: {id: 4}, active: true, event_seq: 1, approval: null,
    messages: [{role: 'user', content: 'old'}], message_ids: [12]};
  const start = {snapshot: original, events: [{seq: 1, kind: 'run_started'}]};
  const text = {from_seq: 1, event_seq: 5, events: [{seq: 5, kind: 'text', data: 'ok'}]};
  const live = mergeSessionFrame(start, text);
  assert.strictEqual(live.snapshot.messages, original.messages);
  assert.equal(live.snapshot.event_seq, 5);
  assert.strictEqual(mergeSessionFrame(live, text), live);
  const done = {from_seq: 5, messages_after: 12, events: [{seq: 7, kind: 'transport_finished'}],
    snapshot: {...original, active: false, event_seq: 7, messages: [{role: 'assistant', content: 'ok'}], message_ids: [17]}};
  const after = mergeSessionFrame(live, done);
  assert.deepEqual(after.snapshot.message_ids, [12, 17]);
  assert.deepEqual(after.snapshot.messages.map(row => row.content), ['old', 'ok']);
  assert.equal(after.snapshot.active, false);
  assert.strictEqual(mergeSessionFrame(after, done), after);
  assert.throws(() => mergeSessionFrame(start, done));
  assert.throws(() => mergeSessionFrame(live, {...done, messages_after: 10}));
  const recovered = mergeSessionFrame(live, {from_seq: 5, snapshot: after.snapshot, events: done.events});
  assert.deepEqual(recovered, after);
});

test('direct tool output stays in tool history instead of appearing as an assistant message', () => {
  const turns = buildConversation([
    {role: 'user', content: '调用工具'},
    {role: 'assistant', content: '完整工具输出'},
    {role: 'user', content: '普通对话'},
    {role: 'assistant', content: '解释与结论'},
  ], [
    {seq: 1, kind: 'run_started', data: {direct_tool: 'run_command'}},
    {seq: 2, kind: 'tool_finished', data: {id: 'call', name: 'run_command', output: '完整工具输出', status: 'completed'}},
    {seq: 3, kind: 'run_started', data: {}},
  ], false);
  assert.equal(turns[0].answer, '');
  assert.equal(turns[0].tools[0].output, '完整工具输出');
  assert.equal(turns[1].answer, '解释与结论');
});

test('command hints include enabled extensions and filter by typed command', () => {
  const extensions = {skills: {review: {enabled: true, description: '评审'}, hidden: {enabled: false}},
    agents: {qa: {enabled: true, role: '检查'}}};
  assert.deepEqual(commandHints(extensions, '/skill').map(item => item.input), ['/skill review\n']);
  assert.ok(commandHints(extensions, '').some(item => item.input === '/agent qa\n' && item.description === '检查'));
});

test('offline command hints include all three built-ins without extensions', () => {
  assert.deepEqual(commandHints({}, '/do').map(item => item.input), ['/doctor']);
  assert.deepEqual(commandHints({}, '/cl').map(item => item.input), ['/clear']);
  assert.deepEqual(commandHints({}, '/co').map(item => item.input), ['/compact']);
});

test('replays streaming text and tools without duplicating saved assistant messages', () => {
  const messages = [
    {role: 'user', content: '第一个问题'},
    {role: 'assistant', content: '旧的回答'},
    {role: 'user', content: '第二个问题'},
    {role: 'assistant', content: '刚'},
  ];
  const events = [
    {seq: 1, kind: 'transport_submitted', data: {}},
    {seq: 1.5, kind: 'run_started', data: {}},
    {seq: 2, kind: 'text', data: '旧的回答'},
    {seq: 3, kind: 'transport_finished', data: {status: '完成'}},
    {seq: 4, kind: 'transport_submitted', data: {}},
    {seq: 4.5, kind: 'run_started', data: {}},
    {seq: 5, kind: 'tool_started', data: {name: 'read_file', call_id: 'one'}},
    {seq: 6, kind: 'tool_finished', data: {name: 'read_file', call_id: 'one', status: 'completed', duration_ms: 7}},
    {seq: 7, kind: 'text', data: '刚'},
    {seq: 8, kind: 'text', data: '找到'},
  ];
  const turns = buildConversation(messages, events, true);
  assert.deepEqual(turns.map(turn => turn.answer), ['旧的回答', '刚找到']);
  assert.deepEqual(turns.map(turn => turn.tools.map(tool => [tool.status, tool.duration])),
    [[], [['completed', 7]]]);
});


test('terminal outcome preserves pause detail across transport completion and not across runs', () => {
  const events = [
    {seq: 1, kind: 'transport_submitted', data: {}},
    {seq: 2, kind: 'state', data: {status:'已暂停', detail:'连续 3 次相同错误'}},
    {seq: 3, kind: 'transport_finished', data: {status:'已暂停'}},
  ];
  assert.deepEqual(executionOutcome(events), {status:'已暂停', detail:'连续 3 次相同错误'});
  assert.deepEqual(executionOutcome([...events, {seq:4,kind:'transport_submitted',data:{}}]), {status:'就绪'});
  assert.deepEqual(executionOutcome([...events, {seq:4,kind:'transport_submitted',data:{}},
    {seq:5,kind:'transport_finished',data:{status:'已拒绝'}}]), {status:'已拒绝'});
});

test('only a saved round-limit failure is resumable and a later reply clears the notice', () => {
  const events = [
    {seq: 1, kind: 'run_started', data: {}},
    {seq: 2, kind: 'state', data: {status: '失败', detail: '达到执行轮数上限，请缩小需求或调整模型配置后续聊'}},
    {seq: 3, kind: 'transport_finished', data: {status: '失败'}},
  ];
  assert.equal(executionOutcome(events).status, '已暂停');
  assert.match(executionOutcome(events).detail, /轮数上限/);
  events.push({seq: 4, kind: 'run_started', data: {}},
    {seq: 5, kind: 'state', data: {status: '失败', detail: '连接异常'}},
    {seq: 6, kind: 'transport_finished', data: {status: '失败'}});
  assert.deepEqual(executionOutcome(events), {status: '失败', detail: '连接异常'});
  events.push({seq: 7, kind: 'run_started', data: {}},
    {seq: 8, kind: 'state', data: {status: '已完成', detail: ''}},
    {seq: 9, kind: 'transport_finished', data: {status: '已完成'}});
  assert.deepEqual(executionOutcome(events), {status: '已完成'});
});

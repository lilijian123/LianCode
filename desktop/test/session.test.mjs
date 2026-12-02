import assert from 'node:assert/strict';
import test from 'node:test';
import { buildConversation, commandHints } from '../src/session.ts';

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


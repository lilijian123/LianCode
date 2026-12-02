import assert from 'node:assert/strict';
import test from 'node:test';
import { activityEntries, groupedToolCalls, parseCheck, parseReview, toolSummary } from '../src/activity-data.ts';
import * as activity from '../src/activity-data.ts';

test('skill activity includes activation method and still shows historical skill events', () => {
  const entries = activityEntries([
    {seq: 1, kind: 'tool', data: {name: 'Skill/review', summary: '核对改动'}},
    {seq: 2, kind: 'skill_activated', data: {name: 'debug', description: '定位根因', trigger: 'automatic'}},
    {seq: 3, kind: 'skill_activated', data: {name: 'format', trigger: 'explicit'}},
  ]);
  assert.deepEqual(entries.map(entry => [entry.type, entry.detail, entry.metadata]), [
    ['skill', 'review', undefined], ['skill', 'debug', '自动匹配 · 已加载'], ['skill', 'format', '用户选择 · 已加载'],
  ]);
});

test('workspace review shows file status, line positions and changed line counts', () => {
  const review = parseReview(
    '新增 empty.txt\n修改 src/main.txt\n--- a/src/main.txt\n+++ b/src/main.txt\n'
    + '@@ -5,2 +5,3 @@\n context\n--- old text\n+++ new text\n+  tail  \n'
    + '\\ No newline at end of file\n删除 image.bin\n二进制或非 UTF-8 文件',
  );
  assert.deepEqual(review.files.map(({path, status, additions, deletions}) => [path, status, additions, deletions]), [
    ['empty.txt', 'added', 0, 0], ['src/main.txt', 'edited', 2, 1], ['image.bin', 'deleted', 0, 0],
  ]);
  assert.deepEqual(review.files[1].lines.slice(1).map(({kind, text, oldLine, newLine}) => [kind, text, oldLine, newLine]), [
    ['context', 'context', 5, 5], ['deletion', '-- old text', 6, undefined],
    ['addition', '++ new text', undefined, 6], ['addition', '  tail  ', undefined, 7],
    ['note', '文件末尾无换行', undefined, undefined],
  ]);
  assert.equal(review.files[2].lines[0].text, '二进制或非 UTF-8 文件');
  assert.equal(parseReview('本次执行无文件变更').notice, '本次执行无文件变更');
});

test('check results keep multiline commands and show exit status apart from raw output', () => {
  assert.deepEqual(parseCheck('D:\\repo\n> echo first\necho second\n失败 · 退出码 2\n**raw**\r\n'), {
    path: 'D:\\repo', command: 'echo first\necho second', status: 'failed', exitCode: 2, output: '**raw**\n',
  });
  assert.equal(parseCheck('D:\\repo\n> npm test\n已取消\n').status, 'cancelled');
});

test('activity merges a completed tool call and identifies reused approval on its resource', () => {
  const entries = activityEntries([
    {seq: 1, kind: 'tool_started', data: {id: 'call', name: 'write_file', source: '内置'}},
    {seq: 2, kind: 'tool_permission', data: {id: 'call', name: 'write_file', decision: 'escalate',
      reason: 'request_approval', approval: 'reused', resource: 'src/note.txt'}},
    {seq: 3, kind: 'tool_finished', data: {id: 'call', name: 'write_file', status: 'completed', output: '**raw**', duration_ms: 0}},
    {seq: 4, kind: 'tool_started', data: {id: 'pending', name: 'read_file'}},
  ]);
  assert.deepEqual(entries.map(entry => [entry.seq, entry.type, entry.status]), [
    [2, 'permission', 'approved'], [3, 'tool', 'completed'], [4, 'tool', 'running'],
  ]);
  assert.equal(entries[0].detail, 'src/note.txt');
  assert.equal(entries[0].label, '沿用本轮批准');
  assert.equal(entries[1].tool.duration, 0);
  assert.equal(entries[1].tool.output, '**raw**');
});

test('activity distinguishes a mode approval from a policy block', () => {
  const entries = activityEntries([
    {seq: 1, kind: 'tool_permission', data: {name: 'write_file', decision: 'escalate', approval: 'approved_mode',
      reason: 'permission_mode', permission_mode: 'assist', resource: 'src/note.txt'}},
    {seq: 2, kind: 'tool_permission', data: {name: 'run_command', decision: 'blocked', reason: 'policy_denied'}},
  ]);
  assert.equal(entries[0].label, '按权限模式自动批准');
  assert.match(entries[0].metadata, /辅助模式/);
  assert.equal(entries[1].status, 'denied');
  assert.match(entries[1].metadata, /项目规则拒绝/);
});

test('history groups consecutive reads across permissions and retains their paths and line counts', () => {
  const events = [
    {seq: 1, kind: 'tool_started', data: {id: 'a', name: 'read_file', arguments: {path: 'src/a.ts'}}},
    {seq: 2, kind: 'tool_started', data: {id: 'b', name: 'read_file', arguments: {path: 'src/b.ts'}}},
    {seq: 3, kind: 'tool_finished', data: {id: 'b', name: 'read_file', status: 'completed', output: '1: b'}},
    {seq: 4, kind: 'tool_permission', data: {id: 'a', name: 'read_file', decision: 'allowed'}},
    {seq: 5, kind: 'tool_finished', data: {id: 'a', name: 'read_file', status: 'completed', output: '1: a\n2: test',
      duration_ms: 2300}},
    {seq: 6, kind: 'tool_finished', data: {id: 'check', name: 'run_command', status: 'failed',
      output: 'D:\\repo\n> npm test\n失败 · 退出码 1\nfailed'}},
    {seq: 7, kind: 'tool_started', data: {id: 'c', name: 'read_file', arguments: {path: 'src/c.ts'}}},
  ];
  const groups = groupedToolCalls(events);
  assert.deepEqual(groups.map(group => group.map(tool => tool.id)), [['a', 'b'], ['check'], ['c']]);
  assert.equal(toolSummary(groups[0][0]), 'src/a.ts · 2 行');
  assert.equal(toolSummary(groups[1][0]), 'npm test');
  assert.equal(groups[0][0].duration, 2300);
  assert.equal(groups[1][0].status, 'failed');
  assert.equal(groups[2][0].status, 'running');
});

test('live output is added before completion and the status reflects only the active run', () => {
  const previous = [
    {seq: 1, kind: 'run_started', data: {}},
    {seq: 2, kind: 'tool_started', data: {id: 'old', name: 'read_file'}},
    {seq: 3, kind: 'transport_submitted', data: {}},
  ];
  assert.equal(activity.toolActivitySummary(previous), '处理中');
  const events = [...previous,
    {seq: 4, kind: 'run_started', data: {}},
    {seq: 5, kind: 'tool_started', data: {id: 'test', name: 'run_command', arguments: {command: 'npm test'}}},
    {seq: 6, kind: 'tool_output', data: {id: 'test', text: 'starting\n'}},
    {seq: 7, kind: 'tool_output', data: {id: 'test', text: 'testing\n'}},
  ];
  assert.equal(activity.toolActivitySummary(events), '运行测试');
  assert.equal(groupedToolCalls(events).at(-1)[0].stream, 'starting\ntesting\n');
  events.push({seq: 8, kind: 'tool_finished', data: {id: 'test', name: 'run_command', status: 'cancelled', output: ''}});
  assert.equal(groupedToolCalls(events).at(-1)[0].output, 'starting\ntesting\n');
  assert.equal(activity.toolActivitySummary(events), '处理中');
});

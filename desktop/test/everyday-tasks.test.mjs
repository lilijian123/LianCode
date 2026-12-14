import assert from 'node:assert/strict';
import test from 'node:test';
import {officeArtifacts, toolActivitySummary} from '../src/activity-data.ts';
import {draftFromTask, taskTemplates, scheduleFields} from '../src/everyday-tasks.ts';

test('project and free chat offer different executable tasks', () => {
  assert.deepEqual(taskTemplates.project.map(task => task.id), ['review', 'test', 'guide', 'word', 'slides', 'briefing']);
  assert.deepEqual(taskTemplates.free.map(task => task.id), ['summary', 'plan', 'polish', 'word', 'slides', 'briefing']);
  assert.match(taskTemplates.project[0].prompt, /不要修改文件/);
  assert.match(taskTemplates.project[1].prompt, /如需执行命令/);
});

test('task templates preserve the user draft and do not duplicate repeated inserts', () => {
  const task = taskTemplates.free[0].prompt;
  assert.equal(draftFromTask('   ', task), task);
  const combined = draftFromTask('原来的文字  ', task);
  assert.equal(combined, '原来的文字\n\n' + task);
  assert.equal(draftFromTask(combined, task), combined);
});

test('office starters work in both contexts without overwriting a draft', () => {
  for (const entries of Object.values(taskTemplates)) {
    const prompt = entries.find(item => item.id === 'briefing').prompt;
    assert.match(prompt, /Word/);
    assert.match(prompt, /PowerPoint/);
    assert.doesNotMatch(prompt, /create_docx|create_pptx/);
    assert.equal(draftFromTask('会议材料', prompt), '会议材料\n\n' + prompt);
  }
});

test('only completed built-in office receipts yield safe workspace links', () => {
  const word = {name: 'create_docx', status: 'completed', source: '内置', arguments: {path: '交付\\材料.docx'}};
  const slides = {...word, name: 'create_pptx', arguments: {path: './交付/材料.pptx'}};
  const results = officeArtifacts([
    word, slides, word, {...word, source: 'MCP/other'}, {...word, status: 'denied'}, {...word, status: 'failed'},
    {...word, arguments: {path: '../其他.docx'}}, {...word, arguments: {path: 'C:\\其他.docx'}},
    {...word, arguments: {path: '材料.exe'}}, {...word, arguments: {path: '//server/work/x.docx'}},
    {...word, arguments: {path: {}}}, {...slides, arguments: {path: '文件.docx'}},
  ]);
  assert.deepEqual(results, [{path: '交付/材料.docx', format: 'Word'}, {path: '交付/材料.pptx', format: 'PowerPoint'}]);
  assert.equal(toolActivitySummary([{seq: 1, kind: 'tool_started', data: {...slides, status: 'running'}}]), '制作演示文稿');
});

test('friendly time choices map to existing cron semantics', () => {
  assert.deepEqual(scheduleFields('once', '08:05', ''), {expression: '5 8 * * *', one_shot: true});
  assert.deepEqual(scheduleFields('daily', '00:00', ''), {expression: '0 0 * * *', one_shot: false});
  assert.deepEqual(scheduleFields('weekdays', '23:59', ''), {expression: '59 23 * * 1-5', one_shot: false});
  assert.deepEqual(scheduleFields('custom', '', ' 0 8 * * * '), {expression: '0 8 * * *', one_shot: false});
  assert.throws(() => scheduleFields('daily', '24:00', ''), /时间/);
  assert.throws(() => scheduleFields('custom', '', '0 8 * *'), /五字段/);
});

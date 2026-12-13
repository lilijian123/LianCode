import assert from 'node:assert/strict';
import test from 'node:test';
import {draftFromTask, taskTemplates, scheduleFields} from '../src/everyday-tasks.ts';

test('project and free chat offer different executable tasks', () => {
  assert.deepEqual(taskTemplates.project.map(task => task.id), ['review', 'test', 'guide']);
  assert.deepEqual(taskTemplates.free.map(task => task.id), ['summary', 'plan', 'polish']);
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

test('friendly time choices map to existing cron semantics', () => {
  assert.deepEqual(scheduleFields('once', '08:05', ''), {expression: '5 8 * * *', one_shot: true});
  assert.deepEqual(scheduleFields('daily', '00:00', ''), {expression: '0 0 * * *', one_shot: false});
  assert.deepEqual(scheduleFields('weekdays', '23:59', ''), {expression: '59 23 * * 1-5', one_shot: false});
  assert.deepEqual(scheduleFields('custom', '', ' 0 8 * * * '), {expression: '0 8 * * *', one_shot: false});
  assert.throws(() => scheduleFields('daily', '24:00', ''), /时间/);
  assert.throws(() => scheduleFields('custom', '', '0 8 * *'), /五字段/);
});

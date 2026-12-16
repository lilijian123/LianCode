import assert from 'node:assert/strict';
import test from 'node:test';
import {localScheduleTime, scheduleSummary} from '../src/schedule-display.ts';

const morning = new Date(2026, 11, 17, 8, 5).toISOString();
const next = '2026-12-17 周四 08:05';

test('schedule dates use local calendar day, weekday and 24-hour clock, not the UTC date', () => {
  assert.equal(localScheduleTime(morning), next);
  assert.equal(localScheduleTime(new Date(2027, 0, 3, 0, 3).toISOString()), '2027-01-03 周日 00:03');
  assert.equal(localScheduleTime('not a date'), '');
  assert.equal(localScheduleTime(null), '');
});

test('the last execution is separate from the next slot and from current queue state', () => {
  const row = {one_shot: false, status: 'waiting', next_run: morning};
  assert.deepEqual(scheduleSummary(row), {next, result: '尚未执行'});
  assert.deepEqual(scheduleSummary({...row, status: 'completed'}), {next, result: '已完成'});
  assert.deepEqual(scheduleSummary({...row, status: 'failed'}), {next, result: '执行失败'});
  assert.deepEqual(scheduleSummary({...row, status: 'pending', last_status: 'completed'}),
    {next: '已排队', result: '已完成'});
  assert.deepEqual(scheduleSummary({...row, status: 'running', last_status: 'failed'}),
    {next: '执行中', result: '执行失败'});
  assert.deepEqual(scheduleSummary(row, false), {next: '已暂停', result: '尚未执行'});
});

test('a finished, missed or invalid one-shot never implies another execution', () => {
  const row = {one_shot: true, next_run: morning};
  for (const status of ['completed', 'failed', 'cancelled']) {
    assert.equal(scheduleSummary({...row, status}).next, '无后续计划');
  }
  assert.deepEqual(scheduleSummary({...row, status: 'expired'}), {next: '已过期', result: '未执行'});
  assert.equal(scheduleSummary({...row, status: 'invalid'}).next, '时间无效');
  assert.equal(scheduleSummary({one_shot: false, status: 'waiting'}).next, '暂无时间');
});

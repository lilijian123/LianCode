import assert from 'node:assert/strict';
import test from 'node:test';
import {doctorGroups, doctorAction} from '../src/doctor-data.ts';

test('optional search is neither a failure nor a successful network probe', () => {
  const git = {id: 'git', status: 'ok'};
  const search = {id: 'search', status: 'skipped'};
  const disabled = {id: 'search', status: 'disabled'};
  assert.deepEqual(doctorGroups([git, search]), {healthy: [git], issues: [], optional: [search]});
  assert.deepEqual(doctorGroups([disabled]), {healthy: [], issues: [], optional: [disabled]});
  assert.equal(doctorAction(search), 'search');
  assert.equal(doctorAction(disabled), 'catalog');
  assert.equal(doctorAction(git), null);
  assert.equal(doctorAction({id: 'search', status: 'ok'}), null);
});

test('failed probes and previously saved warnings remain visible', () => {
  const warning = {id: 'search', status: 'warning'};
  const failed = {id: 'search', status: 'error'};
  const git = {id: 'git', status: 'error'};
  assert.deepEqual(doctorGroups([warning, failed, git]).issues, [warning, failed, git]);
  assert.equal(doctorAction(failed), 'search');
  assert.equal(doctorAction(warning), 'search');
  assert.equal(doctorAction(git), null);
});

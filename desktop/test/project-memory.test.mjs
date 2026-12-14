import assert from 'node:assert/strict';
import test from 'node:test';
import {memoryLabel, memoryReadOnly} from '../src/project-memory.ts';

test('the two sources stay distinguishable even when their titles match', () => {
  const manual = {id: 7, title: '会议纪要', source: '手动', origin: 'sqlite', read_only: false};
  const file = {...manual, id: 'file:7', source: '项目文件', origin: 'file', read_only: true};
  assert.equal(memoryLabel(manual), 'SQLite · 手动');
  assert.equal(memoryLabel(file), '项目文件 · 只读');
  assert.equal(memoryReadOnly(manual), false);
  assert.equal(memoryReadOnly(file), true);
});

test('file identifiers never become editable on missing or inconsistent metadata', () => {
  assert.equal(memoryReadOnly({id: 'file:3'}), true);
  assert.equal(memoryReadOnly({id: '3', origin: 'sqlite', read_only: false}), true);
  assert.equal(memoryReadOnly({id: 3, origin: 'file', read_only: false}), true);
  assert.equal(memoryReadOnly({id: 3, origin: 'sqlite', read_only: true}), true);
  assert.equal(memoryReadOnly({id: 3, source: '旧版记忆'}), false);
});

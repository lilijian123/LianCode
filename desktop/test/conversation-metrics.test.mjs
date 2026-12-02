import assert from 'node:assert/strict';
import test from 'node:test';
import {conversationMetrics, conversationModel} from '../src/conversation-metrics.ts';
import {buildConversation} from '../src/session.ts';

const models = [{name: 'a', model: 'model-a', context_tokens: 1000}, {name: 'b', model: 'model-b', context_tokens: 2000}];
const events = [
  {seq: 1, run: 1, kind: 'run_started', data: {connection: 'a', model: 'model-a'}},
  {seq: 2, run: 1, kind: 'context_window', data: {input_tokens: 600, limit: 1000, cached_tokens: 300, estimated: false}},
  {seq: 3, run: 2, kind: 'run_started', data: {connection: 'b', model: 'model-b'}},
  {seq: 4, run: 2, kind: 'context_window', data: {input_tokens: 200, limit: 2000, cached_tokens: 0, estimated: false}},
];

test('cache and occupancy use only the selected model’s latest run and distinguish zero from an unreported value', () => {
  assert.equal(conversationMetrics(events, models[0]).cache, null);
  assert.deepEqual(conversationMetrics(events, models[1]), {
    input: 200, limit: 2000, cached: 0, fill: 10, cache: 0, estimated: false
  });
  const pending = [...events, {seq: 5, run: 2, kind: 'context_window', data: {input_tokens: 350, limit: 2000, estimated: true}}];
  assert.equal(conversationMetrics(pending, models[1]).cache, null);
  assert.equal(conversationMetrics(pending, models[1]).estimated, true);
});

test('a remembered connection is scoped to its conversation with fallback for removed connections', () => {
  assert.equal(conversationModel(models, 'a', 'b', 'a'), 'b');
  assert.equal(conversationModel(models, 'a', 'removed', 'b'), 'b');
  assert.equal(conversationModel(models, 'a', undefined, undefined), 'a');
});

test('turns retain the answering model after the next message switches models', () => {
  const messages = ['hello', 'one', 'again', 'two'].map((content, index) => ({role: index % 2 ? 'assistant' : 'user', content}));
  assert.deepEqual(buildConversation(messages, events, false).map(turn => turn.model), ['model-a', 'model-b']);
});

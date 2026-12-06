import assert from 'node:assert/strict';
import test from 'node:test';
import {compactOutcome, contextTone, conversationMetrics, conversationModel, sessionSpend, spendingAlerts} from '../src/conversation-metrics.ts';
import {buildConversation} from '../src/session.ts';

const models = [{name: 'a', model: 'model-a', context_tokens: 1000}, {name: 'b', model: 'model-b', context_tokens: 2000}];

test('accumulates cost by currency, marks missing pricing, and fires the configured reminders', () => {
  const usage = [
    {kind: 'usage', data: {currency: 'USD', cost: '0.1'}},
    {kind: 'usage', data: {currency: 'USD', cost: '0.2'}},
    {kind: 'usage', data: {currency: 'CNY', cost: '3.50'}},
    {kind: 'usage', data: {prompt_tokens: 10}},
    {kind: 'context_window', data: {estimated: true}},
    {kind: 'context_window', data: {estimated: false}},
    {kind: 'context_window', data: {estimated: true, purpose: 'compaction'}},
  ];
  const spend = sessionSpend(usage);
  assert.equal(spend.label, '0.3 USD / 3.5 CNY（部分）');
  assert.equal(spend.rounds, 1);
  assert.equal(spendingAlerts(spend, {currency: 'USD', cost: '0.3', rounds: 1}).length, 2);
  assert.equal(spendingAlerts(spend, {currency: 'EUR', cost: '0.1', rounds: 2}).length, 0);
});
const events = [
  {seq: 1, run: 1, kind: 'run_started', data: {connection: 'a', model: 'model-a'}},
  {seq: 2, run: 1, kind: 'context_window', data: {input_tokens: 600, limit: 1000, cached_tokens: 300, estimated: false}},
  {seq: 3, run: 2, kind: 'run_started', data: {connection: 'b', model: 'model-b'}},
  {seq: 4, run: 2, kind: 'context_window', data: {input_tokens: 200, limit: 2000, cached_tokens: 0, estimated: false}},
];

test('cache and occupancy use only the selected model’s latest run and distinguish zero from an unreported value', () => {
  assert.equal(conversationMetrics(events, models[0]).cache, null);
  assert.deepEqual(conversationMetrics(events, models[1]), {
    input: 200, limit: 2000, cached: 0, fill: 10, cache: 0, estimated: false, breakdown: undefined, compactPercent: undefined
  });
  const pending = [...events, {seq: 5, run: 2, kind: 'context_window', data: {input_tokens: 350, limit: 2000, estimated: true}}];
  assert.equal(conversationMetrics(pending, models[1]).cache, null);
  assert.equal(conversationMetrics(pending, models[1]).estimated, true);
});

test('switches ring colors at 65% and above 85%', () => {
  assert.deepEqual([null, 64.9, 65, 85, 85.1].map(contextTone), ['neutral', 'normal', 'warning', 'warning', 'critical']);
});

test('reports the result only after the matching compression request finishes', () => {
  const submitted = {seq: 10, kind: 'transport_submitted', data: {request_id: 'compact'}};
  const result = {seq: 11, kind: 'compact_result', data: {outcome: 'saved', saved_tokens: 3210}};
  const finished = {seq: 12, kind: 'transport_finished', data: {request_id: 'compact', status: '已完成'}};
  assert.equal(compactOutcome([submitted, result], 'compact'), null);
  assert.deepEqual(compactOutcome([submitted, result, finished], 'compact'), {outcome: 'saved', savedTokens: 3210});
  assert.deepEqual(compactOutcome([submitted, finished], 'compact'), {outcome: 'failed', savedTokens: 0});
  assert.equal(compactOutcome([submitted, result, finished], 'other'), null);
});

test('a remembered connection is scoped to its conversation with fallback for removed connections', () => {
  assert.equal(conversationModel(models, 'a', 'b', 'a'), 'b');
  assert.equal(conversationModel(models, 'a', 'removed', 'b'), 'b');
  assert.equal(conversationModel(models, 'a', undefined, undefined), 'a');
});

test('turns retain the answering model after the next message switches models', () => {
  const messages = ['hello', 'one', 'again', 'two'].map((content, index) => ({role: index % 2 ? 'assistant' : 'user', content}));
  assert.deepEqual(buildConversation(messages, events, false).map(turn => [turn.connection, turn.model]),
    [['a', 'model-a'], ['b', 'model-b']]);
});

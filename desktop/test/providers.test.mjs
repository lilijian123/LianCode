import {test} from 'node:test';
import assert from 'node:assert/strict';
import {providerPresets, mergeModels, moveModel, modelsWithManualEntry, applyModelSelection} from '../src/provider-data.ts';

test('DeepSeek offers two protocols with direct networking', () => {
  assert.deepEqual(
    providerPresets.filter(preset => preset.name === 'DeepSeek').map(preset =>
      [preset.endpoint, preset.protocol, preset.network_mode]),
    [['https://api.deepseek.com', 'openai', 'direct'], ['https://api.deepseek.com/anthropic', 'anthropic', 'direct']],
  );
  assert.deepEqual(new Set(providerPresets.map(preset => preset.name)),
    new Set(['DeepSeek', 'Kimi', 'GLM', 'Qwen', 'OpenAI', '自定义 OpenAI 兼容']));
});

test('applying discovered models keeps enabled manual IDs and existing metadata', () => {
  const model = id => ({id, context_tokens: null, max_output_tokens: null});
  const existing = [{...model('deepseek-4pro'), input_price: '0.20'}, model('manual-only'), model('disabled')];
  const catalog = ['deepseek-4.1flash', 'deepseek-4pro', 'disabled'].map(model);
  const result = applyModelSelection(existing, catalog, ['deepseek-4.1flash', 'deepseek-4pro']);
  assert.deepEqual(result, [existing[0], existing[1], catalog[0]]);
});

test('discovery enriches selected models and reordering changes the default', () => {
  const custom = {id: 'edited', context_tokens: 8192, max_output_tokens: null};
  const other = {id: 'new', context_tokens: 65536, max_output_tokens: 4096};
  const catalog = mergeModels([custom], [{...custom, context_tokens: 32768}, other]);
  assert.deepEqual(catalog, [custom, other]);
  assert.deepEqual(moveModel(catalog, 1, 0), [other, custom]);
});

test('saving a provider includes the pending manual model without changing the default', () => {
  const current = [{id: 'deepseek-4pro', context_tokens: 8192, max_output_tokens: null}];
  const all = modelsWithManualEntry(current, ' deepseek-4.1flash ');
  assert.deepEqual(all.map(model => model.id), ['deepseek-4pro', 'deepseek-4.1flash']);
  assert.deepEqual(modelsWithManualEntry(all, 'deepseek-4pro'), all);
  assert.deepEqual(modelsWithManualEntry(all, '  '), all);
});

test('manual entry accepts multiple model IDs and preserves saved metadata', () => {
  const first = {id: 'deepseek-4pro', context_tokens: 65536, max_output_tokens: null, input_price: '2'};
  const models = modelsWithManualEntry([first], 'deepseek-4pro, deepseek-4.1flash deepseek-3.5');
  assert.deepEqual(models.map(model => model.id), ['deepseek-4pro', 'deepseek-4.1flash', 'deepseek-3.5']);
  assert.deepEqual(models[0], first);
});

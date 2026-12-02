import {test} from 'node:test';
import assert from 'node:assert/strict';
import {providerPresets, mergeModels, moveModel} from '../src/provider-data.ts';

test('DeepSeek offers two protocols with direct networking', () => {
  assert.deepEqual(
    providerPresets.filter(preset => preset.name === 'DeepSeek').map(preset =>
      [preset.endpoint, preset.protocol, preset.network_mode]),
    [['https://api.deepseek.com', 'openai', 'direct'], ['https://api.deepseek.com/anthropic', 'anthropic', 'direct']],
  );
  assert.deepEqual(new Set(providerPresets.map(preset => preset.name)), new Set(['DeepSeek', 'Kimi', 'GLM', 'Qwen']));
});

test('discovery enriches selected models and reordering changes the default', () => {
  const custom = {id: 'edited', context_tokens: 8192, max_output_tokens: null};
  const other = {id: 'new', context_tokens: 65536, max_output_tokens: 4096};
  const catalog = mergeModels([custom], [{...custom, context_tokens: 32768}, other]);
  assert.deepEqual(catalog, [custom, other]);
  assert.deepEqual(moveModel(catalog, 1, 0), [other, custom]);
});

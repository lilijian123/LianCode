import assert from 'node:assert/strict';
import test from 'node:test';
import {filterModelGroups, modelPickerGroups, modelSearchVisible} from '../src/model-picker-data.ts';

const groups = [
  {id: 'a', label: 'DeepSeek', models: [{key: 'provider:a:shared', name: 'shared'}, {key: 'provider:a:reason', name: 'reason'}]},
  {id: 'b', label: 'Qwen', models: [{key: 'provider:b:shared', name: 'shared'}, {key: 'provider:b:coder', name: 'qwen-coder'}]},
];

test('matches model and provider names without conflating same-name model IDs', () => {
  assert.deepEqual(filterModelGroups(groups, ' SHARED ').flatMap(group => group.models.map(model => model.key)),
    ['provider:a:shared', 'provider:b:shared']);
  assert.deepEqual(filterModelGroups(groups, 'qwen shared').map(group => group.models.map(model => model.key)),
    [['provider:b:shared']]);
  assert.deepEqual(filterModelGroups(groups, 'missing'), []);
});

test('shows search only when the combined model count exceeds six', () => {
  assert.equal(modelSearchVisible([...groups, groups[0]]), false);
  assert.equal(modelSearchVisible([...groups, {...groups[0], models: [...groups[0].models, groups[1].models[0]]}]), true);
});

test('renders every model in a provider group in catalog order with distinct connection keys', () => {
  const ids = ['deepseek-4.1flash', 'deepseek-4pro', 'deepseek-3.5'];
  const picker = modelPickerGroups({
    models: [{name: "DeepSeek", model: "deepseek-4pro"}],
    model_catalog: [{provider_id: 'deepseek', provider_name: 'DeepSeek', models: ids.map(id => ({
      connection: `provider:deepseek:${id}`, display_name: id, is_default: id === 'deepseek-4pro', capabilities: {},
    }))}],
  });
  assert.deepEqual(picker.map(group => group.label), ['DeepSeek']);
  assert.deepEqual(picker[0].models.map(model => [model.key, model.isDefault]),
    ids.map(id => [`provider:deepseek:${id}`, id === 'deepseek-4pro']));
});

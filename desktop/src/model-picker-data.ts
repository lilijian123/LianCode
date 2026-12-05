import type {Model, Workspace} from './session';

export type PickerModel = Pick<Model, 'context_tokens' | 'input_price' | 'output_price' | 'currency' | 'units'
  | 'tool_calling' | 'vision' | 'reasoning'> & {key: string; name: string; isDefault: boolean};
export type PickerGroup = {id: string; label: string; models: PickerModel[]};

export function modelPickerGroups(workspace: Workspace): PickerGroup[] {
  return workspace.model_catalog.map(group => ({
    id: `provider:${group.provider_id}`, label: group.provider_name, models: group.models.map(model => ({
      ...model.pricing, key: model.connection, name: model.display_name, isDefault: model.is_default,
      context_tokens: model.context_tokens, tool_calling: model.capabilities.tool_use,
      reasoning: model.capabilities.reasoning, vision: model.capabilities.vision,
    })),
  }));
}

export function filterModelGroups(groups: PickerGroup[], query: string) {
  const words = query.trim().toLowerCase().split(/\s+/).filter(Boolean);
  return groups.flatMap(group => {
    const models = group.models.filter(model => {
      const label = `${group.label} ${model.name}`.toLowerCase();
      return words.every(word => label.includes(word));
    });
    return models.length ? [{...group, models}] : [];
  });
}

export function modelSearchVisible(groups: PickerGroup[]) {
  return groups.reduce((count, group) => count + group.models.length, 0) > 6;
}

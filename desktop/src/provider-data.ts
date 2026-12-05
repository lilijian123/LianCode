export type ProviderModel = {id: string; context_tokens: number | null; max_output_tokens: number | null;
  input_price?: string; output_price?: string; currency?: string; units?: number; retries?: number; fallback?: string;
  tool_calling?: boolean | null; vision?: boolean | null; reasoning?: boolean | null};
export type Provider = {
  id: string; name: string; preset: string; endpoint: string; protocol: 'openai' | 'anthropic';
  network_mode: 'direct' | 'system' | 'custom'; proxy_url: string; models: ProviderModel[]; has_secret?: boolean; allow_no_key?: boolean;
};

export const providerPresets = [
  {preset: 'deepseek', name: 'DeepSeek', endpoint: 'https://api.deepseek.com', protocol: 'openai', network_mode: 'direct'},
  {preset: 'deepseek-anthropic', name: 'DeepSeek', endpoint: 'https://api.deepseek.com/anthropic', protocol: 'anthropic', network_mode: 'direct'},
  {preset: 'kimi', name: 'Kimi', endpoint: 'https://api.moonshot.cn/v1', protocol: 'openai', network_mode: 'system'},
  {preset: 'glm', name: 'GLM', endpoint: 'https://open.bigmodel.cn/api/paas/v4', protocol: 'openai', network_mode: 'system'},
  {preset: 'qwen', name: 'Qwen', endpoint: 'https://dashscope.aliyuncs.com/compatible-mode/v1', protocol: 'openai', network_mode: 'system'},
  {preset: 'openai', name: 'OpenAI', endpoint: 'https://api.openai.com/v1', protocol: 'openai', network_mode: 'system'},
  {preset: 'custom-openai', name: '自定义 OpenAI 兼容', endpoint: '', protocol: 'openai', network_mode: 'system'},
] satisfies Pick<Provider, 'preset' | 'name' | 'endpoint' | 'protocol' | 'network_mode'>[];

export function mergeModels(current: ProviderModel[], additions: ProviderModel[]) {
  const catalog = new Map(additions.map(item => [item.id, item]));
  for (const model of current) {
    const discovered = catalog.get(model.id);
    catalog.set(model.id, {
      ...discovered,
      ...model,
      context_tokens: model.context_tokens ?? discovered?.context_tokens ?? null,
      max_output_tokens: model.max_output_tokens ?? discovered?.max_output_tokens ?? null,
    });
  }
  const previous = new Set(current.map(model => model.id));
  return [...current.map(model => catalog.get(model.id)!), ...additions.filter(model => !previous.has(model.id))];
}

export function modelsWithManualEntry(models: ProviderModel[], input: string) {
  const ids = new Set(input.split(/[\s,，]+/).filter(Boolean));
  return ids.size ? mergeModels(models, [...ids].map(id => ({id, context_tokens: null, max_output_tokens: null}))) : models;
}

export function applyModelSelection(current: ProviderModel[], catalog: ProviderModel[], selected: string[]) {
  const available = new Set(catalog.map(model => model.id));
  const enabled = new Set(selected);
  return mergeModels(current.filter(model => !available.has(model.id) || enabled.has(model.id)),
    catalog.filter(model => enabled.has(model.id)));
}

export function moveModel(models: ProviderModel[], from: number, to: number) {
  const ordered = [...models];
  const [model] = ordered.splice(from, 1);
  ordered.splice(to, 0, model);
  return ordered;
}

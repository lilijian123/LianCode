export type CapabilityFields = {tool_calling?: boolean | null; vision?: boolean | null; reasoning?: boolean | null};
type ModelDetails = CapabilityFields & {context_tokens?: number | null; input_price?: string; output_price?: string;
  currency?: string; units?: number};

const capabilities = [['tool_calling', 'Tool Calling'], ['vision', 'Vision'], ['reasoning', 'Reasoning']] as const;

export function modelPricing(model: ModelDetails) {
  if (!model.input_price && !model.output_price) return '';
  const prices = [model.input_price && `入 ${model.input_price}`, model.output_price && `出 ${model.output_price}`].filter(Boolean);
  return `${prices.join(' / ')} ${model.currency || '币种待设'} / ${(model.units ?? 1_000_000).toLocaleString('zh-CN')} Token`;
}

export function modelOptionDetails(model: ModelDetails) {
  return [...capabilities.map(([field, label]) => `${label}${model[field] == null ? ' 未知' : model[field] ? '' : ' 关闭'}`),
    model.context_tokens ? `上下文 ${model.context_tokens.toLocaleString('zh-CN')}` : '上下文 32,768（默认）',
    modelPricing(model)].filter(Boolean).join(' · ');
}

export function ModelMetadata({model}: {model: ModelDetails}) {
  return <span className="model-metadata">
    {capabilities.map(([field, label]) => <small key={field} data-support={model[field] == null ? 'unknown' : model[field] ? 'yes' : 'no'}>
      {label}{model[field] == null ? ' 未知' : model[field] ? '' : ' 关闭'}
    </small>)}
    <small>上下文 {model.context_tokens?.toLocaleString('zh-CN') ?? '32,768（默认）'}</small>
    {modelPricing(model) && <small>{modelPricing(model)}</small>}
  </span>;
}

export function CapabilitySettings({model, change}: {model: CapabilityFields; change: (fields: CapabilityFields) => void}) {
  return <>{capabilities.map(([field, label]) => <label key={field}>{label}
    <select value={model[field] == null ? '' : String(model[field])} onChange={event => {
      const value = event.target.value;
      change({[field]: value === '' ? null : value === 'true'});
    }}>
      <option value="">未知</option>
      <option value="true">支持</option>
      <option value="false">不支持</option>
    </select>
  </label>)}</>;
}

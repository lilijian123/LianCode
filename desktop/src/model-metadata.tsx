import {useState} from 'react';
import {SelectMenu} from './overlays';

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
  return <>{capabilities.map(([field, label]) => <div className="select-field" key={field}>{label}
    <SelectMenu label={label} value={model[field] == null ? '' : String(model[field])}
      options={[{value: '', label: '未知'}, {value: 'true', label: '支持'}, {value: 'false', label: '不支持'}]}
      onChange={value => change({[field]: value === '' ? null : value === 'true'})}/>
  </div>)}</>;
}

export function PricingChoice({kind, value, change}: {
  kind: 'currency' | 'units'; value: string | number; change: (value: string) => void;
}) {
  const currency = kind === 'currency';
  const label = currency ? '币种' : '计价单位';
  const presets = currency ? [
    {value: '', label: '未设置'}, {value: 'CNY', label: '人民币', detail: 'CNY'},
    {value: 'USD', label: '美元', detail: 'USD'}, {value: 'EUR', label: '欧元', detail: 'EUR'},
    {value: 'JPY', label: '日元', detail: 'JPY'},
  ] : [1000, 10000, 1000000].map(value => ({value: String(value), label: `${value.toLocaleString('zh-CN')} Token`}));
  const known = presets.some(item => item.value === String(value));
  const [custom, setCustom] = useState(!known);
  return <>
    <SelectMenu label={label} value={custom || !known ? 'custom' : String(value)}
      options={[...presets, {value: 'custom', label: '自定义'}]} onChange={choice => {
        setCustom(choice === 'custom');
        if (choice !== 'custom') change(choice);
      }}/>
    {custom && <input autoFocus aria-label={`自定义${label}`} value={value} type={currency ? 'text' : 'number'}
      placeholder={currency ? '三位币种代码' : 'Token 数'} min={currency ? undefined : 1} maxLength={currency ? 3 : undefined}
      step={currency ? undefined : 1} onChange={event => change(event.currentTarget.value)}/>}
  </>;
}

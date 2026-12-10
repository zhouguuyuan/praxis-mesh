import { useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import { request } from './api';

interface Proposal {requirement:{tier:string;reasons:string[];context_tokens:number|null;budget_usd:number|null};transport:string;served_model:string|null;cost_usd:number|null;notes:string[]}

export function Models() {
  const [complexity,setComplexity]=useState('medium');
  const [risk,setRisk]=useState('low');
  const [deterministic,setDeterministic]=useState(false);
  const [transport,setTransport]=useState('native');
  const [capabilities,setCapabilities]=useState('');
  const [context,setContext]=useState('');
  const [budget,setBudget]=useState('');
  const suggest=useMutation({mutationFn:()=>request<Proposal>('/models/suggest',{method:'POST',body:JSON.stringify({complexity,risk,deterministic,transport,
    required_capabilities:capabilities.split(',').map(value=>value.trim()).filter(Boolean),context_tokens:context?Number(context):null,budget_usd:budget?Number(budget):null})})});
  return <section><h2>模型能力需求</h2><p className="muted">只建议 deterministic／Sub／Super 等级，不选择 Provider、账号或价格，不发模型请求，不改变现有模型池。</p>
    <form onSubmit={event=>{event.preventDefault();suggest.mutate();}}>
      <label>任务复杂度<select value={complexity} onChange={event=>setComplexity(event.target.value)}><option value="low">低</option><option value="medium">中</option><option value="high">高</option></select></label>
      <label>任务风险<select value={risk} onChange={event=>setRisk(event.target.value)}><option value="low">低</option><option value="medium">中</option><option value="high">高</option></select></label>
      <label className="permission-choice"><input type="checkbox" checked={deterministic} onChange={event=>setDeterministic(event.target.checked)}/>可由确定性逻辑完成</label>
      <label>执行接入<select value={transport} onChange={event=>setTransport(event.target.value)}><option value="native">原生 Runtime</option><option value="gateway">网关能力发现</option></select></label>
      <label>能力标识（逗号分隔，可留空）<input value={capabilities} onChange={event=>setCapabilities(event.target.value)}/></label>
      <label>所需上下文 token（未知留空）<input type="number" min="0" step="1" value={context} onChange={event=>setContext(event.target.value)}/></label>
      <label>预算 USD（未知留空）<input type="number" min="0" step="any" value={budget} onChange={event=>setBudget(event.target.value)}/></label>
      <button className="primary-button" disabled={suggest.isPending}>计算需求建议，不执行模型</button>
    </form>
    {suggest.error&&<p className="error-box" role="alert">{String(suggest.error)}</p>}
    {suggest.data&&<article className="memory-record"><h3>建议等级：{suggest.data.requirement.tier}</h3><ul>{suggest.data.requirement.reasons.map(reason=><li key={reason}>{reason}</li>)}</ul><p>接入：{suggest.data.transport}；实际服务模型：{suggest.data.served_model??'未知'}；实际成本：{suggest.data.cost_usd??'未知'}</p>{suggest.data.notes.map(note=><p className="hint" key={note}>{note}</p>)}</article>}
    <p className="notice">此 API 尚未连接公开模型目录，不能据此证明某个模型满足能力、窗口或预算，也不会读取生产凭据。具体 Runtime 继续使用其原生认证和审批。</p>
  </section>;
}

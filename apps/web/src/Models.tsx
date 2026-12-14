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
  return <section><h2>Model capability requirements</h2><p className="muted">Only suggests a deterministic / Sub / Super tier; does not choose a Provider, account or price, send model requests, or change existing model pools.</p>
    <form onSubmit={event=>{event.preventDefault();suggest.mutate();}}>
      <label>Task complexity<select value={complexity} onChange={event=>setComplexity(event.target.value)}><option value="low">Low</option><option value="medium">Medium</option><option value="high">High</option></select></label>
      <label>Task risk<select value={risk} onChange={event=>setRisk(event.target.value)}><option value="low">Low</option><option value="medium">Medium</option><option value="high">High</option></select></label>
      <label className="permission-choice"><input type="checkbox" checked={deterministic} onChange={event=>setDeterministic(event.target.checked)}/>Can be completed with deterministic logic</label>
      <label>Execution integration<select value={transport} onChange={event=>setTransport(event.target.value)}><option value="native">Native Runtime</option><option value="gateway">Gateway capability discovery</option></select></label>
      <label>Capability IDs (comma-separated, optional)<input value={capabilities} onChange={event=>setCapabilities(event.target.value)}/></label>
      <label>Required context tokens (blank if unknown)<input type="number" min="0" step="1" value={context} onChange={event=>setContext(event.target.value)}/></label>
      <label>Budget in USD (blank if unknown)<input type="number" min="0" step="any" value={budget} onChange={event=>setBudget(event.target.value)}/></label>
      <button className="primary-button" disabled={suggest.isPending}>Suggest requirements without executing a model</button>
    </form>
    {suggest.error&&<p className="error-box" role="alert">{String(suggest.error)}</p>}
    {suggest.data&&<article className="memory-record"><h3>Suggested tier:{suggest.data.requirement.tier}</h3><ul>{suggest.data.requirement.reasons.map(reason=><li key={reason}>{reason}</li>)}</ul><p>Integration:{suggest.data.transport}; served model:{suggest.data.served_model??'Unknown'}; actual cost:{suggest.data.cost_usd??'Unknown'}</p>{suggest.data.notes.map(note=><p className="hint" key={note}>{note}</p>)}</article>}
    <p className="notice">This API is not yet connected to a public model catalog, so it cannot prove that a model meets capability, context window or budget requirements, and it does not read production credentials. Each Runtime keeps using its native authentication and approvals.</p>
  </section>;
}

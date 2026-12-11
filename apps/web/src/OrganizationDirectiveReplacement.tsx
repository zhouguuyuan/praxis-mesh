import { useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import { request } from './api';
import { OrganizationDirectiveScope } from './OrganizationDirectiveScope';

type DirectiveRecord = {
  id: string;
  content: string;
  intent: string;
  status: string;
  role_id: string | null;
  task_id: string | null;
  workspace_id?: string | null;
  supersedes?: string | null;
  targets?: readonly {role_id:string; task_id:string|null; workspace_id:string|null; content:string}[];
};

function DirectiveReference({input, roles, currentWorkspaceId}: {
  input: DirectiveRecord;
  roles: readonly {id:string; name:string}[];
  currentWorkspaceId?: string;
}) {
  return <><p>{input.content}</p><OrganizationDirectiveScope input={input} currentWorkspaceId={currentWorkspaceId}/>
    {!!input.targets?.length && <ul>{input.targets.map(target => <li key={`${target.role_id}/${target.task_id ?? ''}`}>
      <strong>{roles.find(role => role.id === target.role_id)?.name ?? target.role_id}</strong>：{target.content}
      <p className="hint">{target.workspace_id ? `仅工作环境 ${target.workspace_id}` : '同组织全部工作环境'}；
        {target.task_id ? `仅任务 ${target.task_id}` : '职责持续条款'}。
        {target.workspace_id && currentWorkspaceId && target.workspace_id !== currentWorkspaceId ? '不适用于当前工作环境。' : ''}
      </p>
    </li>)}</ul>}
  </>;
}

export function OrganizationDirectiveReplacement({input, directives, roles, currentWorkspaceId, onChange}: {
  input: DirectiveRecord;
  directives: readonly DirectiveRecord[];
  roles: readonly {id:string; name:string}[];
  currentWorkspaceId?: string;
  onChange: () => void;
}) {
  const [selected, setSelected] = useState('');
  const replace = useMutation({
    mutationFn: (previousId: string) => request<{id:string; status:string}>(`/directives/${encodeURIComponent(previousId)}/override`, {
      method: 'POST', body: JSON.stringify({replacement_id: input.id}),
    }),
    retry: false,
    onSettled: onChange,
  });
  if (input.intent !== 'directive') return null;
  const previous = directives.find(item => item.id === input.supersedes);
  const candidates = directives.filter(item => item.id !== input.id && item.intent === 'directive' && item.status === 'active');
  const chosen = candidates.find(item => item.id === selected);
  return <section aria-label="指令替代与前序">
    {input.supersedes && <details>
      <summary>查看被替代的前序指令</summary>
      <p>此记录替代 <code>{input.supersedes}</code>。前序原文保留，不从新指令反推旧指令内容。</p>
      {previous ? <DirectiveReference input={previous} roles={roles} currentWorkspaceId={currentWorkspaceId}/>
        : <p className="hint">当前快照未加载前序原文，请刷新组织状态核对。</p>}
    </details>}
    {input.status === 'active' && input.supersedes === undefined && <p className="hint">此响应未提供替代历史，请使用兼容后端核对；暂不开放替代操作。</p>}
    {input.status === 'active' && input.supersedes === null && candidates.length > 0 && <details>
      <summary>用此指令替代旧指令</summary>
      <form onSubmit={event => {event.preventDefault(); if (chosen) replace.mutate(chosen.id);}}>
        <p className="hint">只撤销你明确选择的旧指令；新指令按自身范围生效，不自动沿用旧职责或工作环境。</p>
        <label>待替代的有效指令<select required value={selected} disabled={replace.isPending} onChange={event => {setSelected(event.target.value); replace.reset();}}>
          <option value="">明确选择一条旧指令</option>
          {candidates.map(item => <option key={item.id} value={item.id}>
            {item.targets?.length ? '多个明确职责' : roles.find(role => role.id === item.role_id)?.name ?? (item.role_id || '组织级')}：{item.content.slice(0, 90)}（{item.id}）
          </option>)}
        </select></label>
        {chosen && <section aria-label="待替代指令预览"><DirectiveReference input={chosen} roles={roles} currentWorkspaceId={currentWorkspaceId}/></section>}
        <button className="secondary-button" disabled={!chosen || replace.isPending}>确认替代所选旧指令</button>
      </form>
    </details>}
    {replace.data && <p role="status">已记录对旧指令 {replace.data.id} 的替代，原文和前序关系保留。</p>}
    {replace.error && <p className="error-box" role="alert">替代未确认：{replace.error.message}。请刷新组织状态核对；没有自动重试。</p>}
  </section>;
}

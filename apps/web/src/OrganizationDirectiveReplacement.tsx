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
      <strong>{roles.find(role => role.id === target.role_id)?.name ?? target.role_id}</strong>: {target.content}
      <p className="hint">{target.workspace_id ? `Only working environment ${target.workspace_id}` : 'All working environments in this organization'};
        {target.task_id ? `Only task ${target.task_id}` : 'Ongoing responsibility clause'}.
        {target.workspace_id && currentWorkspaceId && target.workspace_id !== currentWorkspaceId ? 'Does not apply to the current working environment.' : ''}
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
  return <section aria-label="Directive replacement and predecessor">
    {input.supersedes && <details>
      <summary>View superseded predecessor directive</summary>
      <p>This record supersedes <code>{input.supersedes}</code>. The predecessor text is retained, never inferred from the new directive.</p>
      {previous ? <DirectiveReference input={previous} roles={roles} currentWorkspaceId={currentWorkspaceId}/>
        : <p className="hint">This snapshot has not loaded the predecessor text; refresh organization status to verify.</p>}
    </details>}
    {input.status === 'active' && input.supersedes === undefined && <p className="hint">This response does not include replacement history; check with a compatible backend. Replacement is unavailable for now.</p>}
    {input.status === 'active' && input.supersedes === null && candidates.length > 0 && <details>
      <summary>Use this directive to supersede an old directive</summary>
      <form onSubmit={event => {event.preventDefault(); if (chosen) replace.mutate(chosen.id);}}>
        <p className="hint">Revokes only the old directives you explicitly select; the new directive applies within its own scope and does not inherit old responsibilities or working environments automatically.</p>
        <label>Active directive to supersede<select required value={selected} disabled={replace.isPending} onChange={event => {setSelected(event.target.value); replace.reset();}}>
          <option value="">Explicitly select an old directive</option>
          {candidates.map(item => <option key={item.id} value={item.id}>
            {item.targets?.length ? 'Multiple explicit responsibilities' : roles.find(role => role.id === item.role_id)?.name ?? (item.role_id || 'Organization-level')}: {item.content.slice(0, 90)}({item.id})
          </option>)}
        </select></label>
        {chosen && <section aria-label="Preview directive to supersede"><DirectiveReference input={chosen} roles={roles} currentWorkspaceId={currentWorkspaceId}/></section>}
        <button className="secondary-button" disabled={!chosen || replace.isPending}>Confirm superseding selected old directive</button>
      </form>
    </details>}
    {replace.data && <p role="status">Recorded replacement of old directive {replace.data.id} ; original text and predecessor relationship retained.</p>}
    {replace.error && <p className="error-box" role="alert">Replacement unconfirmed:{replace.error.message}. Refresh organization status to verify; no automatic retry.</p>}
  </section>;
}

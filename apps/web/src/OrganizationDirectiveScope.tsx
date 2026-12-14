type ScopeInput = {
  intent: string;
  status: string;
  role_id: string | null;
  task_id: string | null;
  workspace_id?: string | null;
  targets?: readonly unknown[];
};

export function OrganizationDirectiveScope({input, currentWorkspaceId}: {
  input: ScopeInput;
  currentWorkspaceId?: string;
}) {
  // multi-responsibility input uses each target clause’s canonical scope without mistaking the parent record for an organization broadcast.
  if (input.intent !== 'directive' || input.targets?.length) return null;
  const workspace = input.workspace_id;
  const outside = workspace != null && currentWorkspaceId != null && workspace !== currentWorkspaceId;
  return <section aria-label="Saved directive scope">
    <p className="hint"><strong>Working environment scope:</strong>{workspace === undefined
      ? 'Unknown: scope absent from this response; verify with a compatible backend.'
      : workspace === null ? 'All working environments in this organization' : `Only working environment ${workspace}`}
      {outside && <strong> (does not apply to the current environment)</strong>}
    </p>
    <p className="hint">{input.role_id ? `Responsibility ${input.role_id}` : 'Organization-level, no responsibility restriction'};
      {input.task_id ? `Only task ${input.task_id}` : 'No task restriction'}.
      {input.status === 'active'
        ? workspace === undefined ? 'Verify the persisted scope before deciding whether it applies here.' : 'Active directives load within this scope without expanding native permissions.'
        : 'This record is not yet active or is invalid; it is not a current constraint.'}
    </p>
  </section>;
}

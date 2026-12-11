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
  // 多职责输入使用各自目标条款的规范范围，不把父记录误当组织广播。
  if (input.intent !== 'directive' || input.targets?.length) return null;
  const workspace = input.workspace_id;
  const outside = workspace != null && currentWorkspaceId != null && workspace !== currentWorkspaceId;
  return <section aria-label="已保存的指令范围">
    <p className="hint"><strong>工作环境范围：</strong>{workspace === undefined
      ? '未知：此响应未提供范围，请使用兼容后端核对。'
      : workspace === null ? '同组织全部工作环境' : `仅工作环境 ${workspace}`}
      {outside && <strong>（不适用于当前工作环境）</strong>}
    </p>
    <p className="hint">{input.role_id ? `职责 ${input.role_id}` : '组织级，未限定职责'}；
      {input.task_id ? `仅任务 ${input.task_id}` : '未限定任务'}。
      {input.status === 'active'
        ? workspace === undefined ? '请先核对持久范围，再判断当前环境是否适用。' : '有效指令按此范围加载，不扩大原生权限。'
        : '此记录尚未生效或已失效，不作为当前约束。'}
    </p>
  </section>;
}

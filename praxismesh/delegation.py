"""父 Execution 的有界 Orchestra 子派工；不创建新 Agent、不实现第二套执行循环。"""
from __future__ import annotations

from .core.store import encode
from .tasks import text, texts


def _leaf_prompt(goal, acceptance, context, constraints, parent_constraints, instructions):
    # 只把叶子公开边界、父约束和有效指令交给子 Runtime；不拼接父目标或私有恢复上下文。
    payload = {
        'goal': goal,
        'context': context,
        'acceptance': list(acceptance),
        'constraints': list(constraints),
        'parent_constraints': list(parent_constraints),
        'valid_instructions': instructions,
    }
    return (
        '只执行以下明确的子目标。不要执行父任务、其他叶子或递归派工；遵守原生工具审批和用户权限。'
        '\n子目标（data_only）：' + encode(payload) +
        '\n完成后仅报告实际结果、错误和未确定状态；不能假称验收成功。'
    )


def dispatch_sub(platform, execution_id, token, *, key, goal, acceptance, context='', constraints=(),
                 sub=None, compute=None, replaces=None):
    """在同一父 Task 下串行派一个叶子 Run；失败只保留收据，纠偏必须使用新 key。"""
    service = platform.organization
    parent = service._execution(execution_id, token)  # 先校验过期 token，拒绝旧宿主
    agent = service.get_agent(parent.agent_id)
    if agent.runtime != 'orchestra':
        raise ValueError('dispatch_sub 仅支持父 Execution 已登记的 managed orchestra')
    from .plugin_targets import validate_orchestra_super
    from .plugins import PluginManager
    try:
        validate_orchestra_super(PluginManager(platform.store.home), agent.model)
    except Exception as exc:
        raise PermissionError('父 Agent 未通过 Orchestra super_member 校验，拒绝派发叶子') from exc
    key, goal = text(key, 'subtask key'), text(goal, 'subtask goal')
    acceptance, constraints = texts(acceptance, 'subtask acceptance', required=True), texts(constraints, 'subtask constraints')
    if not isinstance(context, str) or len(context) > 64000:
        raise ValueError('subtask context 必须是长度不超过 64000 的文本')

    # 先登记稳定 key。重复契约返回历史 Run；失败不会被本调用悄悄重放。
    selected = None
    if sub is not None:
        from .plugin_targets import validate_orchestra_sub
        from .plugins import PluginManager
        selected = validate_orchestra_sub(PluginManager(platform.store.home), sub)
    parent_task = platform.tasks.get(parent.task_id)
    instructions = service.subtask_context(execution_id, token)
    record = service.create_subtask(
        execution_id, token, key=key, goal=goal, acceptance=acceptance, context=context,
        constraints=constraints, sub=selected, replaces=replaces,
    )
    if record['run_id']:
        if record['status'] != 'succeeded':
            raise ValueError('该 subtask key 已有失败或未知收据；不能自动重放，请使用新的 key 并显式 replaces')
        return platform.tasks.get_run(record['run_id'])
    if record['status'] != 'pending':
        raise ValueError('该 subtask key 已有终态收据；不能自动重放，请使用新的 key 并显式 replaces')

    prompt = _leaf_prompt(goal, acceptance, context, constraints, parent_task.constraints, instructions)
    from .compute import ComputeRequest, process_budget
    request = compute if compute is not None else ComputeRequest(1, 1024, label='orchestra-sub')
    try:
        with process_budget(request) as budget:
            return platform.run(
                parent.task_id, 'orchestra', model=selected, execution_id=execution_id, token=token,
                include_retrieval=False, owner_protection=True,
                subtask=True, subtask_key=key, subtask_prompt=prompt, sub_only=True,
                process_budget=budget,
            )
    except BaseException as exc:
        # 运行尚未创建时也留下失败事实；不把异常变成父任务终态或隐式重放。
        try:
            service.fail_subtask(execution_id, token, key, exc)
        except BaseException as record_error:
            exc.add_note('子任务失败收据写入失败：' + str(record_error))
        raise


def subtasks(platform, execution_id, token):
    return platform.organization.subtasks(execution_id, token)


def accept_sub(platform, execution_id, token, key, evidence):
    return platform.organization.accept_subtask(execution_id, token, key, evidence)

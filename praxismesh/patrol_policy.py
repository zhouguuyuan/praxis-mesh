"""只读巡检决策。范围由宿主从持久计划解析；不传递目标、会话、检查点或收据原文。"""
from collections import Counter, defaultdict

HEADED_SUPER = 'headed-super'
_ACCEPTED = {'done', 'succeeded'}
_ERRORS = {'failed', 'blocked', 'cancelled', 'unknown'}
_ACTIONS = {
    'task_attention': 'review_receipts',
    'dependency_blocked': 'verify_dependency',
    'acceptance_pending': 'review_receipts',
    'lease_expired': 'review_progress',
    'leaf_attention': 'review_receipts',
    'leaf_acceptance_pending': 'review_receipts',
    'stalled': 'review_progress',
    'dependency_ready': 'verify_dependency',
}


def _attention(member, dependencies, stale):
    status = member['status']
    leaves = member.get('leaf_counts', {})
    unmet = [key for key, state in dependencies.items() if state not in _ACCEPTED]
    if status in _ERRORS or status == 'interrupted':
        return 'task_attention', '任务中断或未通过，请核实已有成果和恢复条件，不要重放', {'status': status}
    if unmet:
        return 'dependency_blocked', '同组前置任务尚未全部验收', {'dependency_ids': unmet}
    if status == 'awaiting_acceptance':
        return 'acceptance_pending', '执行结果待验收，不能据此宣告完成', {}
    if member.get('lease_expired'):
        return 'lease_expired', '任职已失效，请核查执行资源和接管条件', {}
    if _ERRORS.intersection(leaves):
        return 'leaf_attention', '叶子执行出错或状态未知，请检查收据，不要重放', {'leaf_counts': leaves}
    if leaves.get('succeeded'):
        return 'leaf_acceptance_pending', '叶子已返回成功收据，待逐项验收', {'leaf_counts': leaves}
    if stale:
        return 'stalled', '长期没有进度更新，请核查检查点和阻塞项', {}
    return None


def decide(db, planner_id, task_ids, *, now, stale_after):
    """每个成员至多一封当前提醒。完成率的分母是分解出的任务，不含规划者自身。"""
    members = sorted(set(task_ids) - {planner_id})
    if not members:
        raise ValueError('未绑定任何成员任务')
    slots = ','.join('?' for _ in members)
    rows = db.execute(f'''SELECT t.id,t.status,t.updated_at,e.id AS execution_id,e.agent_id,
               e.updated_at AS activity,e.checkpoint_json!='{{}}' AS checkpoint_present,
               json_array_length(e.checkpoint_json,'$.completed_steps') AS completed_steps,
               json_array_length(e.checkpoint_json,'$.pending_actions') AS pending_actions,
               json_array_length(e.checkpoint_json,'$.artifacts') AS artifacts,
               a.work_status,p.expires_at,p.status AS lease_status,
               e.run_id IS NULL AND EXISTS (SELECT 1 FROM json_each(a.capabilities_json)
                   WHERE value=?) AS headed
        FROM tasks t LEFT JOIN executions e ON e.task_id=t.id AND e.status='running'
        LEFT JOIN agents a ON a.id=e.agent_id LEFT JOIN appointments p ON p.id=e.appointment_id
        WHERE t.id IN ({slots}) ORDER BY t.id''', [HEADED_SUPER, *members]).fetchall()
    sources = defaultdict(dict)
    for target, source, status in db.execute(f'''SELECT d.task_id,t.id,t.status FROM task_dependencies d
            JOIN tasks t ON t.id=d.source_task_id WHERE d.task_id IN ({slots})
            AND t.id IN ({slots},?) ORDER BY d.source_task_id''', [*members, *members, planner_id]):
        sources[target][source] = status

    # 只统计当前执行，旧任职和已有替代项的失败不能让新执行永久告警。
    leaves = defaultdict(dict)
    replaced = defaultdict(set)
    for task, key, state, prior in db.execute(f'''SELECT e.task_id,i.native_id,i.status,
            json_extract(i.result_json,'$.replaces') FROM internal_executors i
            JOIN executions e ON e.id=i.execution_id WHERE e.status='running'
            AND i.kind='subtask' AND e.task_id IN ({slots},?)''', [*members, planner_id]):
        leaves[task][key] = state
        if prior:
            replaced[task].add(prior)

    def leaf_counts(task):
        return dict(Counter(value for key, value in leaves[task].items() if key not in replaced[task]))

    mail, progress, issues = {}, [], []
    completed = 0
    status_counts = Counter(row['status'] for row in rows)
    for row in rows:
        task, status = row['id'], row['status']
        member = {'task_id': task, 'status': status, 'execution_id': row['execution_id']}
        progress.append(member)
        if status in _ACCEPTED:
            completed += 1
            continue
        if row['execution_id']:
            member.update(agent_id=row['agent_id'], agent_status=row['work_status'],
                          checkpoint_present=bool(row['checkpoint_present']),
                          lease_expired=row['lease_status'] != 'active' or row['expires_at'] <= now)
            counts = {key: row[key] for key in ('completed_steps', 'pending_actions', 'artifacts')
                      if row[key] is not None}
            if counts:
                member['checkpoint_counts'] = counts
        if task in leaves:
            member['leaf_counts'] = leaf_counts(task)
        stale = status in {'ready', 'running'} and now - max(row['updated_at'], row['activity'] or 0) >= stale_after
        recipient = status == 'running' and row['headed'] and not member.get('lease_expired')
        attention = _attention(member, sources[task], stale)
        if attention:
            kind, summary, detail = attention
            issues.append({'task_id': task, 'kind': kind, **detail})
            if recipient:
                mail[task] = {'kind': kind, 'priority': 'attention', 'action': _ACTIONS[kind],
                              'execution_id': row['execution_id'], 'summary': summary, **detail}
        elif sources[task] and recipient:
            mail[task] = {'kind': 'dependency_ready', 'priority': 'normal',
                          'action': _ACTIONS['dependency_ready'], 'execution_id': row['execution_id'],
                          'summary': '同组前置任务已验收，请核对依赖交付',
                          'dependency_ids': list(sources[task])}

    total = len(members)
    issue_kinds = {issue['kind'] for issue in issues}
    if 'dependency_blocked' in issue_kinds:
        planner_action = _ACTIONS['dependency_blocked']
    elif issue_kinds & {'task_attention', 'acceptance_pending', 'leaf_attention',
                        'leaf_acceptance_pending'}:
        planner_action = 'review_receipts'
    else:
        planner_action = 'review_progress'
    mail[planner_id] = {'kind': 'planner.progress',
                        'priority': 'attention' if issues else 'normal',
                        'action': planner_action,
                        'summary': f'成员任务已验收 {completed}/{total}，{len(issues)} 项需关注',
                        'progress': {'completed': completed, 'total': total, 'completion_rate': completed / total},
                        'status_counts': dict(status_counts),
                        'issues': issues, 'members': progress}
    if planner_id in leaves:
        mail[planner_id]['leaf_counts'] = leaf_counts(planner_id)
    return mail

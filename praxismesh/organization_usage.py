"""从既有执行收据派生资源归属；不创建账本、不推算价格或伪造服务端模型。"""
from collections import defaultdict
from contextlib import nullcontext
from decimal import Decimal
import json
import math


_TOKEN_FIELDS = {
    'input_tokens': 'input_tokens', 'output_tokens': 'output_tokens',
    # 保留原生已报告分量；total/thought/cache 不与其他字段相加推算另一种总量。
    'total_tokens': 'total_tokens', 'thought_tokens': 'thought_tokens',
    'cached_read_tokens': 'cached_read_tokens', 'cached_write_tokens': 'cached_write_tokens',
    'cache_read_input_tokens': 'cache_read_input_tokens',
    'cache_creation_input_tokens': 'cache_creation_input_tokens',
    'cached_input_tokens': 'cached_input_tokens',
    'inputTokens': 'input_tokens', 'outputTokens': 'output_tokens',
    'cacheReadInputTokens': 'cache_read_input_tokens',
    'cacheCreationInputTokens': 'cache_creation_input_tokens',
}


def _amount(value):
    if type(value) not in (int, float) or value < 0:
        return None
    try:
        if not math.isfinite(value):
            return None
    except OverflowError:
        return None
    return Decimal(str(value))


def _tokens(value):
    if not isinstance(value, dict):
        return {}
    return {target: value[key] for key, target in _TOKEN_FIELDS.items()
            if key in value and type(value[key]) is int and value[key] >= 0}


def _receipt(result):
    receipt = result.get('receipt', result)
    return receipt if isinstance(receipt, dict) else {}


def _measure(row):
    result = row.pop('result')
    receipt = _receipt(result)
    session = receipt.get('session_id') or row.get('session_id')
    row.update(requested_model=result.get('requested_model'), served_model=receipt.get('served_model'),
               session_id=session if isinstance(session, str) and session else None,
               included_in_run_id=result.get('included_in_run_id'),
               usage=_tokens(receipt.get('usage')), token_scope='invocation',
               cost_usd=None, cost_scope=('session_tree' if row['runtime'] == 'claude-code' and 'cost_usd' not in receipt else 'invocation'),
               cost_kind='reported', issues=[])
    # 不把 modelUsage 和 usage 相加：前者包含原生子调用，后者可能只有主循环。
    models = receipt.get('modelUsage', receipt.get('model_usage'))
    if isinstance(models, dict) and models:
        counts = defaultdict(int)
        for value in models.values():
            for field, count in _tokens(value).items():
                counts[field] += count
        row['usage'] = dict(counts)
        row['token_scope'] = 'session_tree'
    elif row['runtime'] == 'claude-code':
        row['token_scope'] = 'main_loop'
    if 'total_cost_usd' in receipt:
        row['cost_usd'] = _amount(receipt['total_cost_usd'])
        row['cost_scope'] = 'session_tree'
        row['cost_kind'] = 'client_estimate'
        # 原生崩溃收据可能将累计费用清零；不能据此断言免费。
        if row['cost_usd'] == 0 and receipt.get('is_error') is True:
            row['cost_usd'] = None
            row['issues'].append('error_receipt_zero_cost')
    elif 'cost_usd' in receipt:
        row['cost_usd'] = _amount(receipt['cost_usd'])
    if row['cost_usd'] is None:
        row['issues'].append('cost_not_reported')
    return row


def _collect(service, org_id):
    db = service.store.connection
    rows = {}
    for item in db.execute('''SELECT r.id AS run_id,r.runtime,r.session_id,r.result_json,r.created_at,
            e.id AS execution_id,e.task_id,e.agent_id,a.role_id
            FROM executions e JOIN appointments a ON a.id=e.appointment_id
            JOIN agents g ON g.id=e.agent_id JOIN runs r ON r.id=e.run_id
            WHERE g.organization_id=? ORDER BY r.created_at,r.id''', (org_id,)):
        row = dict(item)
        row.update(source_id='run:' + row['run_id'], source='run', internal_id=None,
                   result=json.loads(row.pop('result_json')))
        rows[row['source_id']] = _measure(row)
    # 叶子 Run 通过 Attempt 的父 Execution 归属，不误记为无主历史 Run。
    for item in db.execute('''SELECT r.id AS run_id,r.runtime,r.session_id,r.result_json,r.created_at,
            e.id AS execution_id,e.task_id,e.agent_id,a.role_id
            FROM runs r JOIN run_attempts ra ON ra.run_id=r.id AND ra.execution_id IS NOT NULL
            JOIN executions e ON e.id=ra.execution_id
            JOIN appointments a ON a.id=e.appointment_id AND a.agent_id=e.agent_id
            JOIN agents g ON g.id=e.agent_id
            JOIN internal_executors i ON i.execution_id=e.id AND i.kind='subtask'
                AND json_extract(i.result_json,'$.run_id')=r.id
            WHERE g.organization_id=? ORDER BY r.created_at,r.id''', (org_id,)):
        row = dict(item)
        row.update(source_id='run:' + row['run_id'], source='subtask_run', internal_id=None,
                   result=json.loads(row.pop('result_json')))
        rows[row['source_id']] = _measure(row)
    # 显式接纳的历史 Run 没有任职事实；保留未知归属，也为恢复累计收据提供基线。
    for item in db.execute('''SELECT r.id AS run_id,r.runtime,r.session_id,r.result_json,r.created_at,r.task_id
            FROM runs r JOIN role_tasks rt ON rt.task_id=r.task_id JOIN roles role ON role.id=rt.role_id
            WHERE role.organization_id=? AND NOT EXISTS (SELECT 1 FROM executions e WHERE e.run_id=r.id)
              AND NOT EXISTS (SELECT 1 FROM run_attempts ra JOIN executions e ON e.id=ra.execution_id
                  JOIN internal_executors i ON i.execution_id=e.id AND i.kind='subtask'
                    AND json_extract(i.result_json,'$.run_id')=r.id
                  WHERE ra.run_id=r.id)
            ORDER BY r.created_at,r.id''', (org_id,)):
        row = dict(item)
        row.update(source_id='run:' + row['run_id'], source='legacy_run', internal_id=None,
                   execution_id=None, agent_id=None, role_id=None,
                   result=json.loads(row.pop('result_json')))
        rows[row['source_id']] = _measure(row)
    # 组织路由的 operational Run 不注册假 Agent；只消费已持久化的真实父引用。
    for item in db.execute('''SELECT d.detail_json FROM directive_records d
            JOIN directives i ON i.id=d.directive_id
            WHERE i.organization_id=? AND d.action='routing_runtime' ORDER BY d.seq''', (org_id,)):
        reference = json.loads(item[0])
        run_id = reference.get('run_id')
        if not isinstance(run_id, str) or 'run:' + run_id in rows:
            continue
        run = db.execute('SELECT * FROM runs WHERE id=? AND task_id=?', (run_id, reference.get('task_id'))).fetchone()
        if run is None:
            continue
        appointment = db.execute('''SELECT a.id,a.agent_id,a.role_id FROM appointments a
                JOIN agents g ON g.id=a.agent_id WHERE a.id=? AND a.agent_id=? AND g.organization_id=?''',
                (reference.get('parent_appointment_id'), reference.get('parent_agent_id'), org_id)).fetchone()
        parent = (db.execute('SELECT id,task_id FROM executions WHERE id=? AND appointment_id=?',
                             (reference.get('parent_execution_id'), appointment['id'])).fetchone()
                  if appointment else None)
        agent = db.execute('SELECT id FROM agents WHERE id=? AND organization_id=?',
                           (reference.get('parent_agent_id'), org_id)).fetchone()
        row = dict(run)
        row = dict(source_id='run:' + run_id, source='routing_run', run_id=run_id,
                   internal_id=None, runtime=row['runtime'], session_id=row['session_id'],
                   created_at=row['created_at'], result=json.loads(row['result_json']),
                   execution_id=parent['id'] if parent else None,
                   agent_id=agent['id'] if agent else None,
                   role_id=appointment['role_id'] if appointment else None,
                   task_id=parent['task_id'] if parent else run['task_id'])
        rows[row['source_id']] = _measure(row)
    for item in db.execute('''SELECT i.id AS internal_id,i.result_json,e.id AS execution_id,
            e.task_id,e.agent_id,e.run_id,e.created_at,a.role_id
            FROM internal_executors i JOIN executions e ON e.id=i.execution_id
            JOIN appointments a ON a.id=e.appointment_id JOIN agents g ON g.id=e.agent_id
            WHERE g.organization_id=? ORDER BY e.created_at,i.id''', (org_id,)):
        row = dict(item)
        result = json.loads(row.pop('result_json'))
        row.update(source_id='internal:' + row['internal_id'], source='internal',
                   result=result, runtime=result.get('runtime'), session_id=None)
        rows[row['source_id']] = _measure(row)
    return sorted(rows.values(), key=lambda row: (row['created_at'], row['source_id']))


def _contributions(rows):
    """恢复 Session 的累计快照取增量；未知重叠不相加。"""
    previous_cost, previous_tokens = {}, {}
    by_run = {row['run_id']: row for row in rows if row['source'] != 'internal'}
    for row in rows:
        row['cost_contribution_usd'] = row['cost_usd']
        row['token_contribution'] = dict(row['usage']) if row['usage'] else None
        key = ('internal' if row['source'] == 'internal' else 'run', row['runtime'], row['session_id'])
        if row['cost_scope'] == 'session_tree':
            if not row['session_id']:
                row['cost_contribution_usd'] = None
                row['issues'].append('cumulative_session_missing')
            else:
                prior = previous_cost.get(key, Decimal(0))
                if row['cost_usd'] is not None and prior is not None:
                    row['cost_contribution_usd'] = row['cost_usd'] - prior if row['cost_usd'] >= prior else None
                    if row['cost_contribution_usd'] is None:
                        row['issues'].append('cumulative_cost_reset')
                else:
                    row['cost_contribution_usd'] = None
                    row['issues'].append('cumulative_cost_baseline_missing')
                previous_cost[key] = row['cost_usd']
        if row['token_scope'] == 'session_tree':
            if not row['session_id']:
                row['token_contribution'] = None
            else:
                prior = previous_tokens.get(key, {})
                current = row['usage']
                row['token_contribution'] = ({field: count - prior.get(field, 0) for field, count in current.items()}
                                             if current and prior is not None and set(prior) <= set(current)
                                             and all(count >= prior.get(field, 0) for field, count in current.items()) else None)
                if prior is None:
                    row['issues'].append('cumulative_token_baseline_missing')
                previous_tokens[key] = current or None
        elif row['session_id']:
            # 主循环字段不构成整棵调用树的累计基线，后续不能与累计快照重复相加。
            previous_tokens[key] = None
    for row in rows:
        if row['source'] != 'internal':
            continue
        parent = by_run.get(row['run_id'])
        included = row['included_in_run_id']
        if included is not None:
            if parent is None or included != parent['run_id'] or parent['execution_id'] != row['execution_id']:
                row['issues'].append('invalid_inclusive_parent')
                row['cost_contribution_usd'] = None
                row['token_contribution'] = None
            else:
                # 明确的宿主收据归属声明，不从父子关系猜测实际计费覆盖。
                row['cost_contribution_usd'] = Decimal(0) if parent['cost_usd'] is not None else None
                row['token_contribution'] = {} if parent['token_scope'] == 'session_tree' else row['token_contribution']
        elif parent is not None:
            if parent['cost_scope'] == 'session_tree':
                row['cost_contribution_usd'] = None
                row['issues'].append('cost_overlap_unknown')
            if parent['token_scope'] == 'session_tree':
                row['token_contribution'] = None
                row['issues'].append('token_overlap_unknown')


def _summary(rows):
    amounts = [row['cost_contribution_usd'] for row in rows if row['cost_contribution_usd'] is not None]
    missing = sum(row['cost_contribution_usd'] is None for row in rows)
    tokens = defaultdict(int)
    for row in rows:
        for field, count in (row['token_contribution'] or {}).items():
            tokens[field] += count
    known = float(sum(amounts, Decimal(0))) if amounts else None
    if known is not None and not math.isfinite(known):
        known = None
        missing = len(rows)
    return {'receipt_count': len(rows), 'cost_usd': known if rows and not missing else None,
            'reported_cost_usd': known, 'cost_status': 'not_measured' if not amounts else ('partial' if missing else 'reported'),
            'missing_cost_receipts': missing,
            'reported_tokens': dict(tokens),
            'token_status': 'reported' if rows and all(row['token_contribution'] is not None for row in rows) else 'partial' if tokens else 'not_measured',
            'cost_kind': 'client_estimate' if any(row['cost_kind'] == 'client_estimate' for row in rows) else 'reported',
            'billing_verified': False}


def organization_usage(service, org_id):
    """只读快照，归属历史任职而非当前角色；未观测调用与真实账单仍未知。"""
    service.get(org_id)
    with nullcontext() if service.store.connection.in_transaction else service.store.transaction():
        rows = _collect(service, org_id)
        _contributions(rows)
        totals = _summary(rows)
        groups = {}
        for field in ('agent_id', 'role_id', 'task_id'):
            buckets = defaultdict(list)
            for row in rows:
                buckets[row[field]].append(row)
            groups[field] = [{field: identity, **_summary(items)} for identity, items in
                             sorted(buckets.items(), key=lambda item: item[0] or '')]
        for row in rows:
            for field in ('cost_usd', 'cost_contribution_usd'):
                row[field] = float(row[field]) if row[field] is not None else None
        return {'organization_id': org_id, 'observed_at': service.clock(),
                'scope': 'observed_receipts_only', **totals,
                'agents': groups['agent_id'], 'roles': groups['role_id'],
                'tasks': groups['task_id'], 'receipts': rows}

"""工作台只读视图；不向浏览器转交租约、路径、进程环境或任务输出。"""

import time

from . import resource_budget


def resources():
    state = resource_budget.snapshot(resource_budget.default_state_dir())
    capacity = state['capacity']
    measured = capacity['measured']
    committed = capacity['committed']
    units = state['units']
    return {
        'sampled_at': time.time(),
        'status': capacity['admissible']['status'],
        'io_status': capacity['io']['status'],
        'leases': None if state['errors'] else len(state['active_leases']),
        'cpu_available': units['cpu_available_units'],
        'memory_units': units['memory_available_units'],
        'quantum_mb': units['memory_quantum_mb'],
        'ram_floor_mb': capacity['host']['ram_floor_mb'],
        'cpu_committed': committed['cpu'],
        'memory_committed_mb': committed['memory_mb'],
        'memory_hole_mb': committed['memory_hole_mb'],
        **{key: measured[key] for key in (
            'effective_cpu', 'cpu_busy_units', 'memory_available_mb', 'swap_used_pct',
            'memory_pressure_full_avg10', 'io_pressure_full_avg10',
        )},
    }


def recent_runs(service, workspace_id: str):
    service.workspaces.get(workspace_id)
    rows = service.store.connection.execute(
        'SELECT r.id, r.task_id, r.runtime, r.status, r.created_at '
        'FROM runs r JOIN tasks t ON r.task_id=t.id WHERE t.workspace_id=? '
        'ORDER BY r.created_at DESC, r.id DESC LIMIT 20', (workspace_id,),
    )
    return {'runs': [dict(row) for row in rows]}

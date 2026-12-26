"""宿主、执行客户端与模型目标分离。计划和实际调用共享同一套选择规则。

- 宿主（harness）：发起派工的客户端；未显式给出时读取 ORCHESTRA_HOST（Pi 扩展设置）。
- 执行客户端（executor）：auto 时 Pi 宿主由 Pi 无头执行，其余宿主沿用目标原生执行器；
  显式指定时严格匹配，不兼容的目标不启动，也不换客户端。
- 目标：指定 --model 时只跑该目标；否则走 canonical 池。Pi 跑池时把池别名交给网关，
  由网关按原顺序、准入与冷却选择（含原生 bridge 与 SeatMux），因此收据不声称具体目标。
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from .execution_policy import CHANNELS, ExecutionPolicy
from .sub_executor import SubTask

POOL = 'agentos-subordinate'
HOSTS = ('pi', 'claude-code', 'gemini', 'codex', 'other')
EXECUTORS = ('auto', 'target', 'pi', 'claude-code', 'gemini', 'agy')
TARGET_CLIENT = {'claude_code': 'claude-code', 'gemini_cli': 'gemini', 'agy': 'agy', 'codex': 'codex'}
LEAF_CONTRACT = ("\n\n严格执行契约：你是 PraxisMesh Super 派发的叶子 Sub。只完成本任务和明确的独占文件范围；"
                 "不得再派发、委派或启动任何嵌套 Agent/Sub，不得扩大范围。若无法完成，立即如实向主 Agent 上报阻塞与已做工作；"
                 "不得声称未验证的成功。保持当前执行通道、原生权限和准入规则，不得绕过权限或重放已启动任务。")


def _same_connection(target, harness, host_channel):
    return (target.native_session_only and harness == TARGET_CLIENT.get(target.agent)
            and host_channel == target.channel)


def ordered_targets(cfg, *, harness=None, host_channel=None, policy=None):
    order = list(cfg.model_pools.get(POOL, ()))
    if policy is None or policy.prefer_same_harness:
        order.sort(key=lambda tid: not _same_connection(cfg.execution_targets[tid], harness, host_channel))
    return order


def _pi_direct(target):
    # 只有 HTTP 目标有单目标 alias；异构池别名不能冒充固定目标，否则费用与收据会失真。
    return (target.agent == 'claude_code' and target.channel == 'gateway' and bool(target.alias)
            and 'messages' in target.capabilities)


@dataclass(frozen=True)
class Dispatch:
    harness: str | None = None
    host_channel: str | None = None
    executor: str = 'auto'
    policy: ExecutionPolicy = ExecutionPolicy()
    sub_only: bool = False

    def __post_init__(self):
        if self.harness is not None and self.harness not in HOSTS:
            raise ValueError('未知宿主客户端')
        if self.host_channel not in (None, 'other') and self.host_channel not in CHANNELS:
            raise ValueError('未知宿主连接')
        if self.executor not in EXECUTORS:
            raise ValueError('未知执行客户端')

    @classmethod
    def from_env(cls, *, harness=None, host_channel=None, **options):
        """本地 CLI/Python 入口读取宿主扩展声明；不向 HTTP 查询泄漏服务进程的身份。"""
        env_host = os.environ.get('ORCHESTRA_HOST') or None
        if host_channel is None and (harness is None or harness == env_host):
            host_channel = os.environ.get('ORCHESTRA_HOST_CHANNEL') or None
        return cls(harness if harness is not None else env_host, host_channel, **options)

    @property
    def client(self):
        if self.executor != 'auto':
            return self.executor
        return 'pi' if self.harness == 'pi' else 'target'

    def worker(self, target, *, pool=False):
        """返回实际执行客户端；None 表示该组合不启动。pool=True 表示经网关池别名执行。"""
        native = TARGET_CLIENT.get(target.agent)
        if self.client == 'pi':
            return 'pi' if pool or _pi_direct(target) else None
        if self.client in ('target', native) and native in ('claude-code', 'gemini', 'agy'):
            return native
        return None

    def pi_pool(self, target_id=None):
        return self.client == 'pi' and target_id is None

    def order(self, cfg, target_id=None):
        """叶子 Sub 只用 canonical 原序池；违反时抛 ValueError，调用方据此拒绝而不启动任务。"""
        if not self.sub_only:
            if self.pi_pool(target_id):
                return list(cfg.model_pools.get(POOL, ()))
            return ordered_targets(cfg, harness=self.harness, host_channel=self.host_channel, policy=self.policy)
        pool = list(cfg.model_pools.get(POOL, ()))
        if not pool:
            raise ValueError('--sub-only 要求当前配置的 agentos-subordinate canonical 池非空；未启动任务')
        if any(tid not in cfg.execution_targets for tid in pool):
            raise ValueError('--sub-only 的 canonical 池引用了未知执行目标；未启动任务')
        if target_id is not None and target_id not in pool:
            raise ValueError(f'--sub-only 的 --model 必须属于 agentos-subordinate canonical 池：{target_id}')
        return pool

    def _pi_candidates(self, cfg, ids, timeout=None):
        from .claude_bridge import bridges
        from .backend_plugins import seatmux_enabled

        self.policy.check('gateway', 'headless_cli', timeout)
        candidates = set()
        for tid in ids:
            target = cfg.execution_targets[tid]
            if target.native_session_only and not bridges(cfg, target):
                continue
            if target.agent == 'agy' and (not seatmux_enabled(cfg) or cfg.external_sub is None):
                continue
            # 网关按整个别名选路，不能由本次调用删掉策略不允许的后端。
            self.policy.check(target.channel, 'seatmux_acp' if target.agent == 'agy' else 'headless_cli')
            candidates.add(tid)
        return candidates

    def plan(self, cfg, target_id=None):
        pool = self.pi_pool(target_id)
        ids = self.order(cfg, target_id)
        ids = ids if target_id is None else [target_id]
        if any(tid not in cfg.execution_targets for tid in ids):
            raise ValueError('派工声明引用了未知执行目标')
        route = ({'executor': 'pi', 'model': POOL, 'selection': 'gateway',
                  'native_bridge': cfg.settings.get('native_claude_bridge') is True}
                 if pool else {'executor': self.client, 'selection': 'orchestra'})
        candidates = self._pi_candidates(cfg, ids) if pool else set(ids)
        rows = []
        for tid in ids:
            row = self.describe(cfg.execution_targets[tid], pool=pool)
            if tid not in candidates:
                row.update(worker=None, methods=[], recommended=None, execution_owner=None,
                           reason='gateway_backend_unavailable')
            rows.append(row)
        return {'pool': POOL, 'order': ids, 'executed': False, 'route': route,
                'host': self.harness, 'host_channel': self.host_channel, 'executor': self.executor,
                'sub_only': self.sub_only, 'policy': self.policy.public(),
                'targets': rows}

    def describe(self, target, *, pool=False):
        same = _same_connection(target, self.harness, self.host_channel)
        worker = self.worker(target, pool=pool)
        methods = []
        if worker:
            methods = ['seatmux_acp' if worker == 'agy' else 'headless_cli']
            if worker == 'claude-code' and same and self.policy.prefer_same_harness and self.executor == 'auto':
                methods = ['native_agent', 'native_teammate', *methods]
        denied, available = [], []
        for method in methods:
            try:
                # Pi 经池别名执行时，宿主连接是网关；目标自身的准入仍由网关判定。
                self.policy.check('gateway' if pool else target.channel, method)
                available.append(method)
            except ValueError as exc:
                denied.append({'method': method, 'reason': str(exc)})
        recommended = available[0] if available else None
        return {'target_id': target.id, 'harness': target.agent, 'worker': worker, 'channel': target.channel,
                'via': 'gateway_pool' if pool else 'target',
                'reason': 'incompatible_executor' if not worker else 'policy_denied' if not recommended else None,
                'requested_model': target.model, 'methods': available, 'recommended': recommended,
                'execution_owner': ('host' if recommended in {'native_agent', 'native_teammate'}
                                    else 'gateway' if recommended else None),
                'executed': False, 'permissions': 'native_authority', 'replay': 'never_after_start',
                'same_connection_declared': same, 'denied_by_policy': denied,
                'host_capability_verified': False,
                'note': '原生 Agent/teammate 须由宿主调用；托管执行仅使用 CLI/ACP'}

    def run(self, cfg, task: SubTask, *, target_id=None, gateway_url=None):
        """本机任务 API，返回收据、退出码、诊断。不会把 cwd 和提示词暴露为 HTTP 写接口。"""
        from .backend_plugins import seatmux_enabled
        from .resource_admission import run_admitted
        from .sub_executor import run_target
        from .sub_pool import run_pool

        def denied(code, message):
            return {'status': 'error', 'executed': False, 'error': {'code': code, 'message': message}}, 2, ''

        if os.environ.get('ORCHESTRA_PI_SUB'):
            return denied('nested_sub', 'Pi Sub 不能再次派工')
        try:
            ids = self.order(cfg, target_id)
        except ValueError as exc:
            return denied('sub_only_violation', str(exc))
        prompt = task.prompt + LEAF_CONTRACT if self.sub_only else task.prompt
        args = (prompt, task.cwd, task.timeout, gateway_url)
        if self.pi_pool(target_id):
            if not ids:
                return denied('pool_missing', 'Pi 池派工需要已配置的 agentos-subordinate 池')
            try:
                if not self._pi_candidates(cfg, ids, task.timeout):
                    return denied('no_target_available', 'Sub 池没有可通过网关访问的目标')
            except ValueError as exc:
                return denied('policy_denied', str(exc))
            execute = lambda: run_pi_pool(cfg, SubTask(prompt, task.cwd, task.timeout), gateway_url)
        elif target_id is None:
            execute = lambda: run_pool(cfg, *args, dispatch=self)
        else:
            target = cfg.execution_targets.get(target_id)
            if target is None:
                return denied('unknown_target', f'未知 Sub 目标：{target_id}')
            worker = self.worker(target)
            if not worker:
                hint = '；可显式使用 --executor target 由目标原生客户端执行' if self.client == 'pi' else ''
                return denied('incompatible_executor', f'{self.client} 不能直接执行目标 {target_id}；未切换客户端{hint}')
            if worker == 'agy' and not seatmux_enabled(cfg):
                return denied('backend_plugin_disabled', 'SeatMux 后端插件已停用')
            try:
                self.policy.check(target.channel, 'seatmux_acp' if worker == 'agy' else 'headless_cli', task.timeout)
            except ValueError as exc:
                return denied('policy_denied', str(exc))
            execute = lambda: run_target(target, cfg.external_sub, *args, worker)
        result, code, diagnostic = run_admitted(self.policy, execute)
        return {**result, 'host': self.harness, 'host_channel': self.host_channel}, code, diagnostic


def run_pi_pool(cfg, task: SubTask, gateway_url=None):
    """一次 Pi 无头会话请求池别名；网关负责目标顺序、冷却与失败转移，未返回的目标与账号保持未知。"""
    from .pi_executor import PiExecutor
    from .sub_executor import validate_task

    def receipt(payload):
        return {**payload, 'target_id': None, 'pool': POOL, 'selection': {'pool': POOL, 'owner': 'gateway'}, 'agent': 'pi',
                'worker': 'pi', 'requested_model': POOL, 'served_model': None,
                'selected_account': payload.get('selected_account')}

    invalid = validate_task(task.prompt, task.cwd, task.timeout, getattr(cfg, 'external_sub', None))
    if invalid is not None:
        return receipt({'status': 'error', 'error': {'code': invalid[0], 'message': invalid[1]}}), 2, ''
    try:
        executor = PiExecutor(gateway_url)
    except ValueError:
        return receipt({'status': 'error', 'error': {'code': 'invalid_gateway',
                                                      'message': 'gateway_url 须为本机 HTTP 网关地址'}}), 2, ''
    payload, code, diagnostic = executor.run_model(
        SubTask(task.prompt, str(Path(task.cwd).expanduser().resolve()), task.timeout), POOL)
    return receipt(payload), code, diagnostic


def dispatch_plan(target, *, harness=None, host_channel=None, policy=None, executor='auto'):
    return Dispatch(harness, host_channel, executor, policy or ExecutionPolicy()).describe(target)

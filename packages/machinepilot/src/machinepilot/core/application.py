"""CLI、HTTP 和调度消费同一应用服务；配置不复制成数据库策略。"""
import json
import shutil
import secrets
import threading
import time

from machinepilot import __version__
from machinepilot.config import ConfigError, read_json
from machinepilot.store import BusyError
from machinepilot.process import ProcessCancelled
from .bridge import EngineBridge
from .catalog import Catalog
from .execution import Executor
from .models import Resource
from .registry import Registry, atomic_yaml, read_yaml
from .state import State, RunCancellation


class Application:
    def __init__(self, layout):
        self.layout = layout
        self.registry = Registry(layout)
        self.catalog = Catalog(layout)
        self.executor = Executor(layout)
        self.bridge = EngineBridge(layout)
        self.scheduler = None
        with State(layout.paths.state) as state:
            self.recovered = state.recover()

    def resources(self):
        values = [{**resource.model_dump(mode='json'), 'origin': 'platform', 'editable': True,
                   'isolation': 'resource-worker'} for resource in self.registry.list()]
        return values + self.bridge.resources()

    def get(self, resource_id):
        if ':' in resource_id:
            return self.bridge.get(resource_id)
        resource = self.registry.get(resource_id)
        return {**resource.model_dump(mode='json'), 'origin': 'platform', 'editable': True, 'isolation': 'resource-worker'}

    def save(self, value, *, create=False, revision=None):
        resource = Resource.model_validate(value)
        self.catalog.validate_policy(resource.plugin, resource.policy)
        saved = self.registry.save(resource.model_dump(mode='json'), create=create, expected_revision=revision)
        if self.scheduler:
            self.scheduler.reload()
        return saved.model_dump(mode='json')

    def enabled(self, resource_id, enabled, revision=None):
        if ':' in resource_id:
            return self.bridge.clean_enabled(resource_id, enabled)
        resource = self.registry.get(resource_id)
        if enabled:
            self.catalog.directory(resource.plugin)
            proposal = self.executor.plan(resource_id)
            if proposal.status not in {'ready', 'unchanged'}:
                raise ConfigError('启用前预览被阻断：' + '; '.join(proposal.warnings))
            for permission in proposal.required_permissions:
                if getattr(resource.permissions, permission, False) is not True:
                    raise ConfigError('启用前尚未授权：' + permission)
        resource.enabled = bool(enabled)
        return self.save(resource.model_dump(mode='json'), revision=revision)

    def discover(self, resource_id):
        if ':' in resource_id:
            return self.bridge.get(resource_id)
        resource = self.registry.get(resource_id)
        facts = self.executor.call(resource, 'discover')
        if resource.plugin == 'smart-workspace':
            with State(self.layout.paths.state) as state:
                state.set('workspace-proposals:' + resource_id, {'revision': resource.revision, 'proposals': facts.get('proposals', [])})
        return facts

    def register_proposal(self, resource_id, index, target_id, name, policy):
        source = self.registry.get(resource_id)
        if source.plugin != 'smart-workspace':
            raise ConfigError('提案来源必须是 SmartWorkspace')
        with State(self.layout.paths.state) as state:
            facts = state.get('workspace-proposals:' + resource_id)
        if not facts or facts['revision'] != source.revision or not 0 <= index < len(facts['proposals']):
            raise ConfigError('提案不存在或工作空间配置已变化；请重新探测')
        candidate = facts['proposals'][index]
        from pathlib import Path
        path = Path(candidate['path'])
        if not path.is_dir() or path.resolve() != path or not path.is_relative_to(Path(source.path)):
            raise ConfigError('提案目标已变化或超出工作空间范围')
        return self.save({'id': target_id, 'name': name, 'plugin': candidate['target_plugin'], 'path': str(path),
                          'policy': policy, 'permissions': {}, 'enabled': False}, create=True)

    def propose(self, resource_id, phase='bootstrap'):
        if ':' in resource_id:
            raise ConfigError('现役引擎保留原策略生成与授权流程，不由通用提案覆盖')
        return self.executor.call(self.registry.get(resource_id), 'configure', phase=phase)

    def plan(self, resource_id, action='operate'):
        if ':' in resource_id:
            if action != 'operate':
                raise ConfigError('现役引擎只接受正式策略动作')
            proposal = {**self.bridge.preview(resource_id),'preview_id':secrets.token_urlsafe(24)}
            with State(self.layout.paths.state) as state:
                state.set('preview:' + resource_id, proposal)
            return proposal
        return self.executor.plan(resource_id, action).model_dump(mode='json')

    def submit(self, resource_id, *, action='operate', plan=None, source_run=None,preview_id=None):
        if preview_id is not None:
            if plan is not None or source_run is not None:raise ConfigError('预览引用不能与自带计划或撤销混用')
            with State(self.layout.paths.state) as state:plan=state.get('preview:'+resource_id)
            if not isinstance(preview_id,str) or not plan or not secrets.compare_digest(preview_id,plan.get('preview_id') or ''):
                raise ConfigError('预览引用不存在或已被新预览替代，请重新预览')
        if ':' not in resource_id:
            return self.executor.submit(resource_id, action=action, plan=plan, source_run=source_run)
        if source_run or action != 'operate':
            raise ConfigError('现役引擎恢复须使用领域专用恢复接口，不能当作通用撤销')
        resource = self.bridge.get(resource_id)
        if not resource['enabled']:
            raise ConfigError('资源尚未启用或引擎已暂停')
        if not plan or plan.get('status') != 'ready' or plan.get('resource_id') != resource_id or plan.get('configuration') != resource['policy']:
            raise ConfigError('请先取得当前现役引擎的有效预览')
        request = {'legacy': True, 'resource_id': resource_id, 'configuration': resource['policy']}
        with State(self.layout.paths.state) as state:
            if state.get('preview:' + resource_id) != plan:
                raise ConfigError('计划不是当前平台生成的现役引擎预览')
            run_id = state.queue(resource_id, action, request, unique=True)
        event = threading.Event()
        with self.executor.mutex:
            self.executor.events[run_id] = event
        self.executor.pool.submit(self._legacy_run, run_id, event)
        return {'run_id': run_id, 'status': 'pending'}

    def _legacy_run(self, run_id, event):
        event=RunCancellation(self.layout.paths.state,run_id,event)
        try:
            with State(self.layout.paths.state) as state:
                request = state.claim(run_id)
                if request is None:
                    return
                result = self.bridge.execute(request['resource_id'], request['configuration'], event)
                state.finish_run(run_id, result.get('status', 'unknown'), result)
        except BaseException as error:
            # 已递交给系统服务的工作可能继续，不伪报“全部取消”。
            status = 'unknown' if isinstance(error, ProcessCancelled) else 'blocked' if isinstance(error, (ConfigError, BusyError)) else 'failed'
            with State(self.layout.paths.state) as state:
                state.finish_run(run_id, status, {'error': str(error), 'boundary': '以领域引擎最终结果为准'})
        finally:
            with self.executor.mutex:
                self.executor.events.pop(run_id, None)

    def clean_snapshot(self):
        value=self.bridge.invoke('clean',['web-state'],timeout=30)
        if value['status']!='success':raise ConfigError('原 Clean 状态读取失败：'+str(value.get('data',value)))
        result=value['data']
        with State(self.layout.paths.state) as state:
            row=state.db.execute("SELECT id,status,result FROM runs WHERE resource_id='clean:management' ORDER BY started DESC LIMIT 1").fetchone()
        if not row:job={'status':'idle'}
        elif row['status'] in {'pending','running'}:job={'status':'running','run_id':row['id']}
        elif row['status']=='success':
            value=json.loads(row['result'])
            job={'status':'finished','result':value.get('data',value),'run_id':row['id']}
        else:job={'status':'failed','error':row['result'],'run_id':row['id']}
        return {**result,'job':job}

    def clean_request(self, path, body):
        from machinepilot.clean_contract import validate_request
        validate_request(path,body)
        request={'legacy_clean':True,'path':path,'body':body}
        if len(json.dumps(request,ensure_ascii=False).encode())>130000:raise ConfigError('Clean 兼容请求过大')
        with State(self.layout.paths.state) as state:
            run_id=state.queue('clean:management',path,request,unique=True)
        event=threading.Event()
        with self.executor.mutex:self.executor.events[run_id]=event
        self.executor.pool.submit(self._clean_run,run_id,event)
        return {'status':'running','run_id':run_id}

    def _clean_run(self, run_id, event):
        event=RunCancellation(self.layout.paths.state,run_id,event)
        try:
            with State(self.layout.paths.state) as state:
                request=state.claim(run_id)
                if request is None:return
                result=self.bridge.invoke('clean',['web-request'],input_text=json.dumps({'path':request['path'],'body':request['body']},ensure_ascii=False),cancel_event=event)
                state.finish_run(run_id,result.get('status','unknown'),result)
        except BaseException as error:
            with State(self.layout.paths.state) as state:
                state.finish_run(run_id,'unknown' if isinstance(error,ProcessCancelled) else 'failed',{'error':str(error),'boundary':'最终以 Clean 原生引擎状态为准'})
        finally:
            with self.executor.mutex:self.executor.events.pop(run_id,None)

    def history(self, limit=100):
        limit = min(500, max(1, limit))
        with State(self.layout.paths.state) as state:
            values = [dict(row, origin='platform') for row in state.history(limit)]
        values.extend(self.bridge.activity())
        return sorted(values, key=lambda item: item.get('started') or 0, reverse=True)[:limit]

    def run(self, run_id):
        with State(self.layout.paths.state) as state:
            row = state.db.execute('SELECT * FROM runs WHERE id=?', (run_id,)).fetchone()
        if not row:
            raise ConfigError('未找到平台任务')
        return dict(row, result=json.loads(row['result']) if row['result'] else None)

    def usage(self):
        agents=[]
        def collect(value):
            if isinstance(value,dict):
                if value.get('cached') is True or value.get('model_called') is False:
                    return  # 保留历史响应作为证据，不把缓存引用再次计为模型调用/费用。
                if {'cost_usd','duration_seconds','status','usage'} <= value.keys():
                    agents.append(value)
                    return
                for child in value.values():collect(child)
            elif isinstance(value,list):
                for child in value:collect(child)
        with State(self.layout.paths.state) as state:
            rows=state.db.execute('SELECT result FROM runs WHERE result IS NOT NULL ORDER BY started DESC LIMIT 1000').fetchall()
        for row in rows:collect(json.loads(row['result']))
        known=[value['cost_usd'] for value in agents if value.get('cost_usd') is not None]
        return {'cost_usd':sum(known) if agents and len(known)==len(agents) else None,'known_cost_usd':sum(known) if known else None,
                'agent_results':len(agents),'unknown_cost_results':len(agents)-len(known),
                'coverage':'近 1000 条平台执行记录中的 Runtime 返回用量；现役引擎原账本未并入，不从缺失记录推断免费'}

    def overview(self):
        from machinepilot.plugins.smart_health.engine import collect
        resources = self.resources()
        with State(self.layout.paths.state) as state:
            counts = {row['status']: row['n'] for row in state.db.execute('SELECT status,COUNT(*) n FROM runs GROUP BY status')}
        return {'at': time.time(), 'system': collect(), 'resources': {'total': len(resources), 'enabled': sum(r['enabled'] for r in resources)},
                'runs': counts, 'activity': self.history(10),
                'ai_usage': self.usage(),
                'scheduler': self.scheduler.status() if self.scheduler else {'running': False, 'owner': '未启动平台 daemon'},
                'version': __version__}

    def automations(self):
        schedules = self.scheduler.views() if self.scheduler else {}
        return [{**resource, 'automation': schedules.get(resource['id'], {'next_run': None, 'state': 'external' if resource['schedule']['owner'] == 'systemd' else 'stopped'})}
                for resource in self.resources()]

    def runtimes(self):
        specs = self.registry.runtimes()
        from machinepilot.runtime_providers.router import CAPABILITIES
        harnesses = []
        for kind, command in [('microagent', None), ('claude', 'claude'), ('codex', 'codex'), ('opencode', 'opencode'), ('external', None)]:
            harnesses.append({'kind': kind, 'available': command is None or bool(shutil.which(command)),
                              'executable': shutil.which(command) if command else None,
                              'authenticated': None, 'live_model_tested': False, 'capabilities':CAPABILITIES[kind]})
        with State(self.layout.paths.state) as state:
            probes={name:state.get('provider-probe:'+name) for name in specs['providers']}
        probes={name:(value['result'] if value and value['configuration']==specs['providers'][name] else {'status':'unverified'}) for name,value in probes.items()}
        return {**specs, 'harnesses': harnesses, 'probes':probes}

    def probe_provider(self,name):
        spec=self.registry.runtimes()['providers'].get(name)
        if spec is None:raise ConfigError('provider 未配置')
        from machinepilot.runtime_providers.probe import check
        result=check(spec)
        with State(self.layout.paths.state) as state:
            state.set('provider-probe:'+name,{'configuration':spec,'result':result})
        return result

    def plugin_action(self, plugin_id, action):
        if action in {'disable', 'uninstall', 'rollback'}:
            if any(r['plugin'] == plugin_id and r['enabled'] for r in self.bridge.resources()):
                raise ConfigError('现役引擎仍有启用策略；先通过领域入口暂停，不能只关目录标志而放任 timer 继续执行')
        if action in {'enable', 'disable'}:
            result = self.catalog.activate(plugin_id, action == 'enable')
        elif action in {'rollback', 'uninstall', 'restore'}:
            result = getattr(self.catalog, action)(plugin_id)
        else:
            raise ConfigError('不支持的插件操作')
        if self.scheduler:
            self.scheduler.reload()
        return result

    def settings(self):
        path = self.layout.paths.config / 'settings.yaml'
        preferences = read_yaml(path) if path.exists() else {'theme': 'system', 'notifications': False, 'locale': 'zh-CN'}
        return {'preferences': preferences, 'paths': {'config': str(self.layout.paths.config), 'state': str(self.layout.paths.state), 'data': str(self.layout.data)},
                'version': __version__, 'recovered_unknown_runs': self.recovered,
                'scheduler': self.scheduler.status() if self.scheduler else {'running': False},
                'security': {'bind': 'loopback', 'third_party_sandbox': bool(shutil.which('bwrap')), 'new_resources_default': 'disabled'}}

    def save_settings(self, value):
        if set(value) != {'theme', 'notifications', 'locale'} or value['theme'] not in {'system', 'light', 'dark'} or type(value['notifications']) is not bool or value['locale'] != 'zh-CN':
            raise ConfigError('界面设置格式不合法')
        atomic_yaml(self.layout.paths.config / 'settings.yaml', value)
        return self.settings()

    def close(self):
        if self.scheduler:
            self.scheduler.stop()
        self.executor.close()

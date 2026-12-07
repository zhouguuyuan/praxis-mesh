"""同一队列供 CLI/API/调度使用；隔离失败不降级宿主执行。"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext, ExitStack
import json
import os
from pathlib import Path
import shutil
import secrets
import sys
import threading

from machinepilot.config import ConfigError, parse_json
from machinepilot.process import ProcessCancelled
from machinepilot.store import BusyError
from .catalog import Catalog, manifest_at
from .context import Context
from .models import Resource, ActionPlan
from .registry import Registry
from .state import State, RunCancellation


class Executor:
    def __init__(self,layout):
        self.layout=layout
        self.registry=Registry(layout)
        self.catalog=Catalog(layout)
        self.pool=ThreadPoolExecutor(max_workers=2,thread_name_prefix='mach-job')
        self.events={}
        self.mutex=threading.Lock()

    def _private_state(self,resource):
        return self.layout.paths.state/'resources'/resource.id

    def _request(self,resource,operation,run_id='preview',**extra):
        return {'resource':resource.model_dump(mode='json'),'operation':operation,'run_id':run_id,
                'state_dir':str(self._private_state(resource)),'home':str(self.layout.paths.home) if self.layout.paths.home else None,
                'runtime_specs':self.registry.runtimes() if resource.permissions.ai else {'runtimes':{},'providers':{}},**extra}

    def _pin(self,resource):
        directory=self.catalog.directory(resource.plugin)
        specs=self.registry.runtimes() if resource.permissions.ai else {'runtimes':{},'providers':{}}
        runtimes={name:specs['runtimes'][name] for name in set(resource.runtimes.values()) if name in specs['runtimes']}
        providers={value['provider']:specs['providers'][value['provider']] for value in runtimes.values() if value.get('provider') in specs['providers']}
        records=self.catalog.settings()['extensions']
        extensions={value['extension']:records.get(value['extension']) for value in runtimes.values() if value.get('extension')}
        return {'directory':str(directory),'manifest':manifest_at(directory).model_dump(mode='json'),
                'runtime_specs':{'runtimes':runtimes,'providers':providers},'runtime_extensions':extensions}

    def _sandbox(self,resource,directory,*,write=False):
        if not shutil.which('bwrap'):raise ConfigError('缺少 bwrap；不降级为无隔离插件执行')
        args=['bwrap','--die-with-parent','--unshare-pid','--unshare-ipc','--unshare-uts','--new-session']
        if not resource.permissions.network:args+=['--unshare-net']
        for value in ('/usr','/bin','/lib','/lib64'):
            if Path(value).exists():args+=['--ro-bind',value,value]
        for value in ('/etc/ssl','/etc/ca-certificates','/etc/passwd','/etc/group','/etc/nsswitch.conf','/etc/localtime'):
            if Path(value).exists():args+=['--ro-bind',value,value]
        if resource.permissions.network and Path('/etc/resolv.conf').exists():args+=['--ro-bind','/etc/resolv.conf','/etc/resolv.conf']
        args+=['--proc','/proc','--dev','/dev','--tmpfs','/tmp','--dir','/tmp/home','--setenv','HOME','/tmp/home']
        code=Path(__file__).resolve().parents[2]
        prefix=Path(sys.prefix)
        for path in dict.fromkeys((code,prefix,directory)):
            args+=['--ro-bind',str(path),str(path)]
        state=self._private_state(resource);state.mkdir(parents=True,exist_ok=True,mode=0o700)
        reads=list(resource.permissions.read_paths)
        if resource.path:reads.append(resource.path)
        permissions=resource.permissions
        target_write=write and any((permissions.write,permissions.trash,permissions.archive,permissions.backup,permissions.restore,permissions.permanent_delete,permissions.dependency_update))
        writes=list(permissions.write_paths) if target_write else []
        if resource.path and write and any((permissions.write,permissions.trash,permissions.archive,permissions.dependency_update)):
            writes.append(resource.path)
        for value in dict.fromkeys(reads):
            path=Path(value)
            if path.exists() and (not write or value not in writes):args+=['--ro-bind',value,value]
        if write:
            for value in dict.fromkeys(writes):
                path=Path(value)
                if not path.exists():
                    raise ConfigError('worker 写入范围必须有已存在的授权挂载点；将目标放入明确授权的既有父目录：'+value)
                if path.resolve()!=path.absolute():raise ConfigError('写入挂载点含符号链接')
                if code.is_relative_to(path) or prefix.is_relative_to(path):raise ConfigError('资源写范围包含平台代码/运行环境，拒绝自修改')
                args+=['--bind',value,value]
        args+=['--bind',str(state),str(state)]
        for name in ('restic','uv','node','npm','git','docker','claude','codex','opencode'):
            executable=shutil.which(name)
            if not executable:continue
            target=Path(executable).resolve()
            args+=['--ro-bind',str(target),executable]
            if target!=Path(executable):args+=['--ro-bind',str(target),str(target)]
            if target.suffix in {'.js','.mjs'}:
                package=target.parent.parent
                args+=['--ro-bind',str(package),str(package)]
        return args

    def _resolve_runtime(self,resource,request,phase,env):
        selected=request['runtime_specs']['runtimes'].get(resource.runtimes.get(phase),{})
        if not selected.get('extension'):return None
        runtime_directory=self.catalog.directory(selected['extension'])
        extension_manifest=manifest_at(runtime_directory)
        if extension_manifest.type!='runtime-provider':raise ConfigError('所选扩展不是 runtime-provider')
        from jsonschema import Draft202012Validator
        from machinepilot.config import read_json
        if not Draft202012Validator(read_json(runtime_directory/'policy.schema.json')).is_valid(selected.get('config',{})):
            raise ConfigError('Runtime 扩展配置不符合 Schema')
        for permission in extension_manifest.permissions:
            if getattr(resource.permissions,permission,None) is not True:raise ConfigError('Runtime 扩展所需资源权限未授权：'+permission)
        config_ref=selected.get('config',{}).get('api_key_env')
        if config_ref and config_ref in os.environ:env[config_ref]=os.environ[config_ref]
        selected=dict(selected);selected.pop('extension')
        selected.update(kind='external',argv=[sys.executable,'-I',str(runtime_directory/extension_manifest.entrypoint)],env_refs=[*selected.get('env_refs',[]),*([config_ref] if config_ref else []),'MACH_RUNTIME_CONFIG'])
        request['runtime_specs']['runtimes'][resource.runtimes[phase]]=selected
        env['MACH_RUNTIME_CONFIG']=json.dumps(selected.get('config',{}),ensure_ascii=False)
        return runtime_directory

    def call(self,resource,operation,*,run_id='preview',cancel_event=None,execution_pin=None,**extra):
        if execution_pin is not None and self._pin(resource)!=execution_pin:
            raise ConfigError('插件或 Runtime/provider 版本已变化，请重新预览')
        directory=Path(execution_pin['directory']) if execution_pin else self.catalog.directory(resource.plugin)
        manifest=manifest_at(directory)
        builtin=directory.is_relative_to(Path(__file__).resolve().parents[1]/'plugins')
        request=self._request(resource,operation,run_id,**extra)
        if execution_pin is not None:
            # 请求可在扩展解析时修改，不能修改队列持久化的版本快照。
            request['runtime_specs']=json.loads(json.dumps(execution_pin['runtime_specs']))
        if builtin and resource.plugin=='smart-health':
            from machinepilot.plugins.smart_health.engine import collect
            request['host_sample']={**collect(resource.policy.get('process_names',[])),'producer':'host-psutil'}
        if builtin and resource.plugin=='smart-workspace' and resource.policy.get('ports',True):
            from machinepilot.plugins.smart_workspace.engine import host_ports
            request['host_ports']=host_ports(resource.path)
        state=self._private_state(resource);state.mkdir(parents=True,exist_ok=True,mode=0o700)
        # 主机上的进程上下文不外泄给插件，凭据只给明确选择的内置 Runtime/备份适配器。
        env={key:value for key,value in os.environ.items() if key in {'PATH','LANG','LC_ALL','SSL_CERT_FILE','SSL_CERT_DIR'}}
        env['PYTHONDONTWRITEBYTECODE']='1'
        if builtin:
            refs=[]
            if resource.plugin=='smart-backup':refs.append(resource.policy.get('password_env'))
            if resource.permissions.ai:
                for name in resource.runtimes.values():
                    runtime=request['runtime_specs']['runtimes'].get(name,{})
                    provider=request['runtime_specs']['providers'].get(runtime.get('provider'),{})
                    refs.append(provider.get('api_key_env'))
                    refs.extend(runtime.get('env_refs',[]))
            for ref in refs:
                if ref and ref in os.environ:env[ref]=os.environ[ref]
        request['runtime_identity']=json.loads(json.dumps(request['runtime_specs']))
        runtime_directory=None
        planned=extra.get('plan',{})
        snapshot=planned.get('snapshot',{})
        runtime_needed=operation=='configure'
        if operation=='execute':
            runtime_needed=(resource.plugin=='smart-git' and bool(planned.get('actions'))) or (resource.plugin=='smart-health' and resource.policy.get('diagnose') and bool(snapshot.get('anomalies'))) or (resource.plugin=='smart-organizer' and bool(snapshot.get('classification_requested')))
        if builtin and resource.plugin=='smart-health' and operation=='execute' and resource.policy.get('diagnose'):
            from machinepilot.plugins.smart_health.engine import evaluate
            with State(state) as saved:
                runtime_needed=bool(evaluate(request['host_sample'],resource.policy,saved.get('health'))['anomalies'])
        if builtin and resource.permissions.ai and runtime_needed:
            try:
                runtime_directory=self._resolve_runtime(resource,request,extra.get('phase','operate'),env)
            except ConfigError as error:
                if resource.plugin!='smart-health':raise
                request['runtime_error']=str(error)  # 诊断不可用不能阻断指标生产。
        command=[sys.executable,'-I',str(directory/manifest.entrypoint)]
        sandbox=self._sandbox(resource,directory,write=operation in {'execute','undo'})
        if runtime_directory:sandbox+=['--ro-bind',str(runtime_directory),str(runtime_directory)]
        boundary=nullcontext(None)
        if resource.plugin=='smart-service':
            if resource.policy.get('backend','systemd-user')=='compose':
                from .compose_broker import broker
            else:
                from .service_broker import broker
            boundary=broker(resource,write=operation=='execute',cancel_event=cancel_event)
        with ExitStack() as stack:
            socket_path=stack.enter_context(boundary)
            if socket_path:
                sandbox+=['--ro-bind',str(socket_path),str(socket_path),'--setenv','MACH_SERVICE_BROKER',str(socket_path)]
            phase=extra.get('phase','operate')
            selected=request['runtime_specs']['runtimes'].get(resource.runtimes.get(phase),{})
            if builtin and resource.permissions.ai and runtime_needed and selected and selected.get('kind')!='microagent' and not request.get('runtime_error'):
                from .agent_broker import broker as agent_broker
                socket_path=stack.enter_context(agent_broker(resource,selected,request['runtime_specs']['providers'],state/'agent',phase=phase,environment=env,cancel_event=cancel_event))
                sandbox+=['--ro-bind',str(socket_path),str(socket_path),'--setenv','MACH_AGENT_BROKER',str(socket_path)]
            from machinepilot.daemon_process import run as run_worker
            result=run_worker([*sandbox,'--',*command],input_text=json.dumps(request,ensure_ascii=False,allow_nan=False),env=env,
                               timeout=resource.schedule.timeout_seconds,max_output_bytes=4*1024*1024,cancel_event=cancel_event)
        try:envelope=parse_json(result['stdout'])
        except ValueError as error:raise ConfigError('worker 没有返回合法 JSON：'+result['stderr'][-1500:]) from error
        if result['returncode'] or not envelope.get('ok'):
            raise ConfigError(envelope.get('error','插件执行失败'))
        return envelope['result']

    def plan(self,resource_id,action='operate'):
        resource=self.registry.get(resource_id)
        self.catalog.validate_policy(resource.plugin,resource.policy)
        pin=self._pin(resource)
        proposal=ActionPlan.model_validate(self.call(resource,'plan',action=action,execution_pin=pin))
        if self._pin(resource)!=pin:raise ConfigError('预览期间插件或 Runtime/provider 变化，请重试预览')
        proposal.preview_id=secrets.token_urlsafe(24)
        with State(self.layout.paths.state) as state:
            state.set('preview:'+resource_id,proposal.model_dump(mode='json'))
            state.set('preview-pin:'+resource_id,pin)
        return proposal

    def submit(self,resource_id,*,action='operate',plan=None,source_run=None):
        resource=self.registry.get(resource_id)
        if not resource.enabled and not source_run:raise ConfigError('资源尚未启用')
        self.catalog.validate_policy(resource.plugin,resource.policy)
        pin=self._pin(resource)
        if source_run:
            with State(self.layout.paths.state) as state:
                source=state.db.execute('SELECT r.*,q.request FROM runs r JOIN run_requests q ON q.run_id=r.id WHERE r.id=?',(source_run,)).fetchone()
            if not source or source['resource_id']!=resource_id or source['action']=='undo':
                raise ConfigError('撤销来源不属于该资源的原执行记录')
            result=json.loads(source['result']) if source['result'] else {}
            original=json.loads(source['request'])['resource']
            if not result.get('undo_available') or source['status'] in {'pending','running'}:
                raise ConfigError('该运行没有可用撤销记录')
            if (original['path'],original['plugin'])!=(resource.path,resource.plugin):
                raise ConfigError('资源路径或插件已变化，不能将旧撤销记录应用到新资源')
            required={'smart-clean':['restore'],'smart-organizer':['restore','write'],'smart-dependency':['restore','dependency_update']}.get(resource.plugin)
            if required is None:raise ConfigError('此插件不支持通用撤销')
            if resource.plugin=='smart-clean' and original['policy'].get('mode')=='archive':required.append('write')
            proposal=ActionPlan(resource_id=resource.id,plugin=resource.plugin,action='undo',configuration=resource.model_dump(mode='json'),required_permissions=required)
        else:
            proposal=ActionPlan.model_validate(plan) if plan else self.plan(resource_id,action)
            with State(self.layout.paths.state) as state:
                if state.get('preview:'+resource_id)!=proposal.model_dump(mode='json'):
                    raise ConfigError('计划不是当前执行器生成的有效预览，请重新预览')
                if state.get('preview-pin:'+resource_id)!=pin:
                    raise ConfigError('预览后的插件或 Runtime/provider 已变化，请重新预览')
            if proposal.action!=action:raise ConfigError('动作与预览不匹配')
        if proposal.configuration!=resource.model_dump(mode='json'):raise ConfigError('配置已变化，不能执行旧计划')
        if proposal.status not in {'ready','unchanged'}:raise ConfigError('计划被阻断：'+'; '.join(proposal.warnings))
        for permission in proposal.required_permissions:
            if getattr(resource.permissions,permission,None) is not True:raise ConfigError('未授权：'+permission)
        request={'resource':resource.model_dump(mode='json'),'plan':proposal.model_dump(mode='json'),'source_run':source_run,'execution_pin':pin}
        with State(self.layout.paths.state) as state:
            run_id=state.queue(resource_id,'undo' if source_run else action,request,unique=True)
        event=threading.Event()
        with self.mutex:self.events[run_id]=event
        self.pool.submit(self._run,run_id,event)
        return {'run_id':run_id,'status':'pending'}

    def _run(self,run_id,event):
        event=RunCancellation(self.layout.paths.state,run_id,event)
        resource=None
        try:
            with State(self.layout.paths.state) as state:
                request=state.claim(run_id)
                if request is None:return
                resource=Resource.model_validate(request['resource'])
                current=self.registry.get(resource.id)
                if current!=resource:raise ConfigError('排队期间配置已变化，任务取消执行')
                pin=request.get('execution_pin')
                if pin is None or self._pin(resource)!=pin:
                    raise ConfigError('排队任务缺少有效插件/Runtime 版本快照或版本已变化，请重新预览')
                required=set(request['plan']['required_permissions'])
                source_write=bool(required & {'write','trash','archive','dependency_update'}) or bool(request.get('source_run'))
                paths={value:False for value in [resource.path,*resource.permissions.read_paths] if value}
                if resource.path:paths[resource.path]=source_write
                if required & {'write','trash','archive','backup','restore','permanent_delete','dependency_update'} or request.get('source_run'):
                    paths.update({value:True for value in resource.permissions.write_paths})
                if resource.plugin=='smart-service':
                    key=resource.policy.get('unit',resource.id)
                    if resource.policy.get('backend')=='compose':
                        key='compose/'+resource.policy.get('docker_host','').replace('/','_')+'/'+resource.policy.get('compose_project','')+'/'+resource.policy.get('service','')
                    paths[str(self.layout.paths.state/'service-locks'/key)]=bool(request['plan']['actions'])
                with state.lease(run_id,paths):
                    if request.get('source_run'):
                        result=self.call(resource,'undo',run_id=run_id,source_run=request['source_run'],cancel_event=event,execution_pin=pin)
                    else:result=self.call(resource,'execute',run_id=run_id,plan=request['plan'],cancel_event=event,execution_pin=pin)
                if resource.plugin=='smart-health' and result.get('data',{}).get('sample'):
                    state.metric(resource.id,result['data']['sample'])
                state.finish_run(run_id,result.get('status','unknown'),result)
        except BaseException as error:
            with State(self.layout.paths.state) as state:
                state.finish_run(run_id,('unknown' if resource and resource.plugin=='smart-service' else 'cancelled') if isinstance(error,ProcessCancelled) else ('blocked' if isinstance(error,(ConfigError,BusyError)) else 'failed'),{'error':str(error)})
        finally:
            with self.mutex:self.events.pop(run_id,None)

    def cancel(self,run_id):
        with State(self.layout.paths.state) as state:changed=state.cancel(run_id)
        with self.mutex:
            if run_id in self.events:self.events[run_id].set()
        return {'status':'cancellation_requested' if changed else 'not_running','run_id':run_id}

    def close(self):
        with self.mutex:
            for event in self.events.values():event.set()
        self.pool.shutdown(wait=True,cancel_futures=True)

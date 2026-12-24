"""独立插件 worker 的严格 JSON 请求/结果协议。"""
import importlib
import json
import sys
from pathlib import Path

from machinepilot.config import parse_json
from machinepilot.core.context import Context
from machinepilot.core.models import Resource, ActionPlan
from machinepilot.core.state import State
from machinepilot.layout import Layout


def engine_for(plugin_id):
    if plugin_id not in {'smart-clean','smart-git','smart-backup','smart-health','smart-service','smart-organizer','smart-dependency','smart-workspace'}:
        raise ValueError('不是内置插件')
    return importlib.import_module('machinepilot.plugins.'+plugin_id.replace('-','_')+'.engine')


def main(plugin_id=None):
    try:
        raw=sys.stdin.buffer.read(4*1024*1024+1)
        if len(raw)>4*1024*1024:raise ValueError('worker 请求超过预算')
        request=parse_json(raw.decode())
        resource=Resource.model_validate(request['resource'])
        if plugin_id and resource.plugin!=plugin_id:raise ValueError('入口与资源插件不一致')
        engine=engine_for(resource.plugin)
        layout=Layout.resolve(request.get('home'))
        state_path=Path(request['state_dir'])
        with State(state_path) as state:
            context=Context(layout,resource,state,request.get('run_id','preview'),runtime_specs=request.get('runtime_specs'))
            context.isolated_worker=True
            context.runtime_error=request.get('runtime_error')
            context.runtime_identity=request.get('runtime_identity',context.runtime_specs)
            context.host_sample=request.get('host_sample')
            context.host_ports=request.get('host_ports')
            operation=request['operation']
            if operation=='configure':
                from machinepilot.core.lifecycle import propose
                result=propose(resource,context,engine,request.get('phase','bootstrap'),Path(engine.__file__).with_name('policy.schema.json'))
            elif operation=='accept-structure' and resource.plugin=='smart-clean':result=engine.accept_structure(resource,context,request['directories'])
            elif operation=='discover':result=engine.discover(resource,context)
            elif operation=='plan':result=engine.plan(resource,context,request.get('action','operate')).model_dump(mode='json')
            elif operation=='undo':result=engine.undo(resource,request['source_run'],context).model_dump(mode='json')
            elif operation=='execute':
                proposal=ActionPlan.model_validate(request['plan'])
                if proposal.configuration!=resource.model_dump(mode='json') or proposal.plugin!=resource.plugin or proposal.resource_id!=resource.id:
                    raise ValueError('计划配置/资源已失效')
                if proposal.status not in {'ready','unchanged'}:raise ValueError('计划尚未就绪，不执行')
                if not resource.enabled:raise ValueError('资源未启用')
                for permission in proposal.required_permissions:context.need(permission)
                result=engine.execute(resource,proposal,context).model_dump(mode='json')
            else:raise ValueError('未知 worker 操作')
        print(json.dumps({'ok':True,'result':result},ensure_ascii=False,allow_nan=False))
        return 0
    except Exception as error:
        print(json.dumps({'ok':False,'error':str(error)},ensure_ascii=False))
        return 1


if __name__=='__main__':
    raise SystemExit(main())

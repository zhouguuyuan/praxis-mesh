"""只读系统指标和持续阈值；高占用不是终止进程授权。"""
import os
from pathlib import Path
import shutil
import time

import psutil

from machinepilot.core.models import ActionPlan, ExecutionResult, AgentRequest
from machinepilot.process import run_process


def gpu():
    executable=shutil.which('nvidia-smi')
    if not executable:return {'status':'unavailable','reason':'未发现可用 GPU 厂商采集工具'}
    try:
        result=run_process([executable,'--query-gpu=index,name,memory.total,memory.used,utilization.gpu,temperature.gpu','--format=csv,noheader,nounits'],timeout=3,max_output_bytes=65536)
        if result['returncode']:return {'status':'unavailable','reason':'nvidia-smi 未成功返回，未获取 GPU 指标'}
        import csv
        devices=[]
        for row in csv.reader(result['stdout'].splitlines()):
            if len(row)!=6:continue
            number=lambda value:float(value.strip()) if value.strip().replace('.','',1).isdigit() else None
            devices.append({'index':row[0].strip(),'name':row[1].strip(),'memory_total_mib':number(row[2]),'memory_used_mib':number(row[3]),'utilization_percent':number(row[4]),'temperature_c':number(row[5])})
        return {'status':'available' if devices else 'unavailable','devices':devices,'source':'nvidia-smi'}
    except (OSError,RuntimeError):return {'status':'unavailable','reason':'厂商工具超时或不可执行'}


def collect(process_names=()):
    memory, swap = psutil.virtual_memory(), psutil.swap_memory()
    disk = psutil.disk_usage('/')
    processes = []
    if process_names:
        for process in psutil.process_iter(['pid','name','memory_info','create_time']):
            try:
                if process.info['name'] in process_names:
                    processes.append({'pid':process.pid,'name':process.info['name'],'rss':process.info['memory_info'].rss,'started':process.info['create_time']})
            except (psutil.Error, OSError):
                continue
    return {'at':time.time(),'cpu_percent':psutil.cpu_percent(interval=0.1),'cpu_count':os.cpu_count(),
            'memory_percent':memory.percent,'memory_available_bytes':memory.available,'memory_total_bytes':memory.total,
            'swap_percent':swap.percent,'swap_used_bytes':swap.used,'swap_total_bytes':swap.total,
            'disk_percent':disk.percent,'disk_free_bytes':disk.free,'disk_total_bytes':disk.total,
            'load_per_cpu':os.getloadavg()[0] / (os.cpu_count() or 1), 'load':list(os.getloadavg()),
            'processes':processes,'gpu':gpu(),'producer':'psutil',
            'smart':{'status':'unavailable','reason':'未授权读取设备 SMART'}}


def evaluate(sample, policy, previous=None):
    previous = previous or {}
    alpha = policy.get('baseline_alpha', 0.2)
    counters, baseline, anomalies = {}, {}, []
    for metric, default in [('cpu_percent',95),('memory_percent',90),('swap_percent',90),('disk_percent',90),('load_per_cpu',1.5)]:
        value = sample[metric]
        old = previous.get('baseline',{}).get(metric, value)
        baseline[metric] = round(alpha * value + (1 - alpha) * old, 4)
        counters[metric] = previous.get('counters',{}).get(metric,0) + 1 if value > policy.get(metric,default) else 0
        if counters[metric] >= policy.get('consecutive_samples',3):
            anomalies.append({'metric':metric,'value':value,'threshold':policy.get(metric,default),'samples':counters[metric]})
    return {'baseline':baseline,'counters':counters,'anomalies':anomalies,'sample':sample,
            'diagnosis':'not_requested','actions_taken':[]}


def discover(resource, context):
    return getattr(context,'host_sample',None) or collect(resource.policy.get('process_names',[]))


def plan(resource, context, action='operate'):
    sample = discover(resource, context)
    value = evaluate(sample, resource.policy, context.state.get('health'))
    return ActionPlan(resource_id=resource.id, plugin=resource.plugin, action=action,
                      configuration=resource.model_dump(mode='json'), snapshot=value,
                      actions=[{'type':'record_metrics','anomalies':value['anomalies']}])


def execute(resource, proposal, context):
    value = evaluate(discover(resource,context),resource.policy,context.state.get('health'))
    if not value['anomalies']:
        context.state.set('diagnosis-signature',None)
    elif resource.policy.get('diagnose',False):
        if not resource.permissions.ai or not resource.permissions.network:
            value['diagnosis']={'status':'unavailable','reason':'诊断需要独立 ai/network 授权；指标采集继续'}
        else:
            runtime=context.runtime_identity['runtimes'].get(resource.runtimes.get('operate'))
            signature={'metrics':sorted(item['metric'] for item in value['anomalies']),'runtime':runtime,'provider':context.runtime_identity['providers'].get((runtime or {}).get('provider'))}
            if context.state.get('diagnosis-signature')==signature:
                value['diagnosis']={'status':'unchanged','reason':'同一持续异常已尝试诊断，不重复调用模型','previous':context.state.get('last-diagnosis')}
            else:
                from machinepilot.config import ConfigError
                context.state.set('diagnosis-signature',signature)
                try:
                    reply=context.agent(AgentRequest(task='解释持续健康异常，给出只读诊断建议；不能终止进程、修改服务或声称已经恢复。',context={'sample':value['sample'],'anomalies':value['anomalies'],'baseline':value['baseline']},output_schema={'type':'object','properties':{'summary':{'type':'string'},'recommendations':{'type':'array','items':{'type':'string'}}},'required':['summary','recommendations'],'additionalProperties':False}))
                    value['diagnosis']=reply.model_dump(mode='json')
                except ConfigError as error:
                    value['diagnosis']={'status':'unavailable','reason':str(error)}
                context.state.set('last-diagnosis',value['diagnosis'])
    context.state.set('health', value)
    context.state.metric(resource.id, value['sample'])
    return ExecutionResult(status='success', message='指标已记录；诊断单独报告，没有执行进程终止或服务恢复', data=value)

"""只读系统指标和持续阈值；高占用不是终止进程授权。"""
import os
import re
import shutil
import time
from pathlib import Path

import psutil

from machinepilot.core.models import ActionPlan, AgentRequest, ExecutionResult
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


def _read(path):
    try:return Path(path).read_text()
    except (OSError,ValueError):return None


def _number(text):
    try:return int(text)
    except (TypeError,ValueError):return None


def parse_vmstat(text, keys=('pswpin', 'pswpout')):
    """按请求顺序返回累计页数；缺失为 None。"""
    values = {}
    for line in (text or '').splitlines():
        fields = line.split()
        if len(fields) == 2 and fields[0] in keys:
            values[fields[0]] = fields[1]
    return tuple(_number(values.get(key)) for key in keys)


def parse_psi(text):
    """/proc/pressure/memory -> {'some': avg10, 'full': avg10}。"""
    result: dict[str, float | None] = {'some': None, 'full': None}
    for line in (text or '').splitlines():
        kind,*fields=line.split() or ['']
        for field in fields:
            if field.startswith('avg10=') and kind in result:
                try:result[kind]=float(field[6:])
                except ValueError:pass
    return result


def parse_meminfo_bytes(text, key):
    for line in (text or '').splitlines():
        name,_,rest=line.partition(':')
        if name==key and rest.split():
            value=_number(rest.split()[0])
            return value*1024 if value is not None else None
    return None


def parse_swaps(text):
    """/proc/swaps（kB，路径八进制转义）-> 设备列表，不含 usb 判定。"""
    devices=[]
    for line in (text or '').splitlines()[1:]:
        fields=line.split()
        if len(fields)<5:continue
        size,used,priority=(_number(value) for value in fields[2:5])
        devices.append({'path':re.sub(r'\\([0-7]{3})',lambda match:chr(int(match.group(1),8)),fields[0]),'type':fields[1],
                        'size_bytes':size*1024 if size is not None else None,'used_bytes':used*1024 if used is not None else None,'priority':priority})
    return devices


def _usb(device):
    if device['type']!='partition':return False
    # 分区的 sysfs 实路径位于父磁盘之下，因此一次 realpath 即可覆盖父设备。
    return '/usb' in os.path.realpath('/sys/class/block/'+os.path.basename(os.path.realpath(device['path'])))


def zswap():
    enabled=(_read('/sys/module/zswap/parameters/enabled') or '').strip()
    meminfo=_read('/proc/meminfo')
    return {'enabled':{'Y':True,'N':False}.get(enabled),'compressor':(_read('/sys/module/zswap/parameters/compressor') or '').strip() or None,
            'pool_bytes':parse_meminfo_bytes(meminfo,'Zswap'),'stored_bytes':parse_meminfo_bytes(meminfo,'Zswapped')}


def swap_top(limit=5):
    entries=[]
    try:pids=[name for name in os.listdir('/proc') if name.isdigit()]
    except OSError:return []
    for pid in pids:
        text=_read(f'/proc/{pid}/status') or ''
        swapped=parse_meminfo_bytes(text,'VmSwap')
        if swapped:entries.append({'pid':int(pid),'name':next((line.split(':',1)[1].strip() for line in text.splitlines() if line.startswith('Name:')),''),'swap_bytes':swapped})
    return sorted(entries,key=lambda item:item['swap_bytes'],reverse=True)[:limit]


def swap_rate(sample, previous_sample, source='swap'):
    """两次采样间同一来源换入+换出 MB/s；缺基线、时间不前进或计数回退为 None。"""
    try:
        elapsed=sample['at']-previous_sample['at']
        pages_in = sample[f'{source}_pages_in'] - previous_sample[f'{source}_pages_in']
        pages_out = sample[f'{source}_pages_out'] - previous_sample[f'{source}_pages_out']
    except (KeyError,TypeError):return None
    if elapsed<=0 or pages_in<0 or pages_out<0:return None
    return round((pages_in+pages_out)*os.sysconf('SC_PAGE_SIZE')/elapsed/1e6,3)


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
    pages_in, pages_out, compressed_in, compressed_out = parse_vmstat(
        _read('/proc/vmstat'), ('pswpin', 'pswpout', 'zswpin', 'zswpout'))
    pressure=parse_psi(_read('/proc/pressure/memory'))
    swap_devices=[{**device,'usb':_usb(device)} for device in parse_swaps(_read('/proc/swaps'))]
    return {'at':time.time(),'swap_pages_in':pages_in,'swap_pages_out':pages_out,
            'zswap_pages_in': compressed_in, 'zswap_pages_out': compressed_out,
            'memory_pressure_some_avg10':pressure['some'],'memory_pressure_full_avg10':pressure['full'],
            'zswap':zswap(),'swap_devices':swap_devices,'swap_top':swap_top(),'cpu_percent':psutil.cpu_percent(interval=0.1),'cpu_count':os.cpu_count(),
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
    prior = previous.get('sample') or {}
    sample = {**sample, 'swap_io_mb_per_second': swap_rate(sample, prior),
              'zswap_io_mb_per_second': swap_rate(sample, prior, 'zswap')}
    for metric, default in [('cpu_percent',95),('memory_percent',90),('swap_percent',90),('disk_percent',90),('load_per_cpu',1.5),
                            ('swap_io_mb_per_second',20),('memory_pressure_some_avg10',10)]:
        value = sample.get(metric)
        if value is None:
            # 指标不可用：计数归零，保留已有基线，不用缺失值污染 EWMA。
            counters[metric] = 0
            if metric in previous.get('baseline',{}):baseline[metric] = previous['baseline'][metric]
            continue
        old = previous.get('baseline',{}).get(metric, value)
        baseline[metric] = round(alpha * value + (1 - alpha) * old, 4)
        counters[metric] = previous.get('counters',{}).get(metric,0) + 1 if value > policy.get(metric,default) else 0
        if counters[metric] >= policy.get('consecutive_samples',3):
            anomalies.append({'metric':metric,'value':value,'threshold':policy.get(metric,default),'samples':counters[metric]})
    return {'baseline':baseline,'counters':counters,'anomalies':anomalies,'sample':sample,
            'memory_advice':memory_advice(sample,anomalies),'diagnosis':'not_requested','actions_taken':[]}


def memory_advice(sample, anomalies):
    """确定性只读建议；不执行动作、不调用模型。"""
    advice=[]
    if (sample.get('zswap') or {}).get('enabled') is False:
        advice.append('未启用 zswap：运行 sudo mach memory install')
    if any(item['metric']=='swap_io_mb_per_second' for item in anomalies):
        names='、'.join(item['name'] for item in sample.get('swap_top') or [] if item.get('name'))
        advice.append(f"swap 持续换入换出 {sample['swap_io_mb_per_second']} MB/s（内存抖动）"+(f"；占用 swap 最多的进程：{names}" if names else ''))
    if any(item['metric']=='memory_pressure_some_avg10' for item in anomalies):
        advice.append(f"内存压力 PSI some avg10={sample['memory_pressure_some_avg10']}%：任务正在等待内存")
        compressed = sample.get('zswap_io_mb_per_second')
        disk = sample.get('swap_io_mb_per_second')
        if compressed is not None and disk is not None and compressed > disk:
            advice.append(f'压缩池换页 {compressed} MB/s，磁盘换页 {disk} MB/s；用 mach memory status --seconds 10 检查重复索引和构建并发')
    if any(device.get('usb') and device.get('used_bytes') for device in sample.get('swap_devices') or []):
        advice.append('外置 USB swap 正在使用；拔盘前先运行 sudo mach memory detach')
    return advice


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

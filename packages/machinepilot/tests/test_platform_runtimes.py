import contextlib
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import threading

import pytest

from machinepilot.core.models import AgentRequest
from machinepilot.runtime_providers.router import invoke
from machinepilot.runtime_providers.tools import Tools
from machinepilot.config import ConfigError
from machinepilot.process import ProcessCancelled

SCHEMA={'type':'object','properties':{'summary':{'type':'string'}},'required':['summary'],'additionalProperties':False}


@contextlib.contextmanager
def provider(kind='openai-compatible',tool_path=None,output=None):
    calls=[]
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_POST(self):
            value=json.loads(self.rfile.read(int(self.headers['Content-Length'])));calls.append(value)
            if kind=='anthropic':
                text=json.dumps({'summary':'SDK stream 完成'})
                start={'id':'msg_fixture','type':'message','role':'assistant','content':[],'model':'fixture-served','stop_reason':None,'stop_sequence':None,'usage':{'input_tokens':4,'output_tokens':0}}
                frames=[('message_start',{'type':'message_start','message':start}),('content_block_start',{'type':'content_block_start','index':0,'content_block':{'type':'text','text':''}}),('content_block_delta',{'type':'content_block_delta','index':0,'delta':{'type':'text_delta','text':text}}),('content_block_stop',{'type':'content_block_stop','index':0}),('message_delta',{'type':'message_delta','delta':{'stop_reason':'end_turn','stop_sequence':None},'usage':{'output_tokens':8}}),('message_stop',{'type':'message_stop'})]
                raw=''.join('event: '+name+'\ndata: '+json.dumps(data)+'\n\n' for name,data in frames).encode();content_type='text/event-stream'
            elif kind=='ollama':
                raw=json.dumps({'model':'local-fixture','done':True,'done_reason':'stop','message':{'role':'assistant','content':'{"summary":"本地完成"}'},'eval_count':8,'prompt_eval_count':5}).encode();content_type='application/json'
            else:
                message={'role':'assistant','content':json.dumps(output if output is not None else {'summary':'完成'})};reason='stop'
                if tool_path and len(calls)==1:
                    message={'role':'assistant','content':None,'tool_calls':[{'id':'fixture_call','type':'function','function':{'name':'read_file','arguments':json.dumps({'path':str(tool_path)})}}]};reason='tool_calls'
                raw=json.dumps({'id':'fixture','object':'chat.completion','created':0,'model':'fixture-served','choices':[{'index':0,'finish_reason':reason,'message':message}],'usage':{'prompt_tokens':10,'completion_tokens':10,'total_tokens':20}}).encode();content_type='application/json'
            self.send_response(200);self.send_header('Content-Type',content_type);self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:yield {'kind':kind,'base_url':'http://127.0.0.1:'+str(server.server_port),'model':'fixture-requested','api_key_env':'MACH_FIXTURE_KEY'},calls
    finally:server.shutdown();server.server_close();thread.join(timeout=2)


@pytest.mark.parametrize('kind',['openai-compatible','anthropic','ollama'])
def test_real_sdk_or_local_protocol_without_paid_model(tmp_path,monkeypatch,kind):
    monkeypatch.setenv('MACH_FIXTURE_KEY','fixture-only-not-a-real-key')
    with provider(kind) as (spec,calls):
        result=invoke({'kind':'microagent','provider':'fixture'},AgentRequest(task='测试',output_schema=SCHEMA),{'fixture':spec},tmp_path/'runtime')
    assert result.status=='success',result
    assert len(calls)==1 and result.usage['complete'] is True
    assert result.cost_usd is None
    assert result.model in {'fixture-served','local-fixture'}


def test_multi_turn_readonly_tools_and_unauthorized_path_stop(tmp_path,monkeypatch):
    monkeypatch.setenv('MACH_FIXTURE_KEY','fixture')
    root=tmp_path/'resource';root.mkdir();file=root/'note.txt';file.write_text('fixture content')
    request=AgentRequest(task='读取登记文本',output_schema=SCHEMA,allowed_tools=['read_file'],read_paths=[str(root)],allow_content=True)
    with provider(tool_path=file) as (spec,calls):
        result=invoke({'kind':'microagent','provider':'fixture'},request,{'fixture':spec},tmp_path/'agent')
    assert result.status=='success' and len(calls)==2,result
    assert 'fixture content' in calls[-1]['messages'][-1]['content']
    outside=tmp_path/'private.txt';outside.write_text('not authorized')
    with provider(tool_path=outside) as (spec,calls):
        denied=invoke({'kind':'microagent','provider':'fixture'},request,{'fixture':spec},tmp_path/'denied')
    assert denied.status=='blocked' and len(calls)==1 and '超出' in denied.error


def test_tools_symlink_secret_content_permission_and_budget(tmp_path):
    root=tmp_path/'resource';root.mkdir();(root/'note').write_text('hello');(root/'.env').write_text('secret');(root/'link').symlink_to(root/'note')
    tools=Tools(AgentRequest(task='test',output_schema=SCHEMA,allowed_tools=['read_file'],read_paths=[str(root)]))
    for path in (root/'note',root/'.env',root/'link'):
        with pytest.raises(ConfigError):tools.call('read_file',{'path':str(path)})
    with pytest.raises(ConfigError):tools.call('shell',{'command':'anything'})
    event=threading.Event();event.set()
    with pytest.raises(ProcessCancelled):invoke({'kind':'external','argv':[sys.executable]},AgentRequest(task='test',output_schema=SCHEMA),{},tmp_path/'cancel',cancel_event=event)


def fake_cli(path,name,envelope):
    script=path/name
    script.write_text('#!/usr/bin/python3\nimport json,os,sys\n'+envelope+'\n')
    script.chmod(0o700)


@pytest.mark.parametrize('kind',['external','claude','codex','opencode'])
def test_cli_protocol_completion_and_readonly_contract(tmp_path,monkeypatch,kind):
    output='{"summary":"fixture"}'
    if kind=='external':program='print(json.dumps({"output":{"summary":"fixture"}}))'
    elif kind=='claude':program='print(json.dumps({"subtype":"success","is_error":False,"permission_denials":[],"structured_output":{"summary":"fixture"},"usage":{"fixture_argv":sys.argv[1:]}}))'
    elif kind=='codex':program='print(json.dumps({"type":"item.completed","item":{"type":"agent_message","text":'+repr(output)+'}}));print(json.dumps({"type":"turn.completed","usage":{"input_tokens":2,"output_tokens":3,"fixture_argv":sys.argv[1:]}}))'
    else:program='print(json.dumps({"type":"text","part":{"text":'+repr(output)+'}}));print(json.dumps({"type":"step_finish","part":{"reason":"stop"}}))'
    fake_cli(tmp_path,kind,program)
    monkeypatch.setenv('PATH',str(tmp_path)+':'+os.environ['PATH'])
    runtime={'kind':kind}
    if kind=='external':runtime['argv']=[str(tmp_path/kind)]
    result=invoke(runtime,AgentRequest(task='fixture',output_schema=SCHEMA),{},tmp_path/'work')
    assert result.status=='success',result
    assert result.model is None and result.cost_usd is None
    argv=(result.usage or {}).get('fixture_argv',[])
    if kind=='codex':assert '--sandbox' in argv and 'read-only' in argv and '--ignore-user-config' in argv
    if kind=='claude':assert '--safe-mode' in argv and argv[argv.index('--tools')+1]==''


@pytest.mark.parametrize('kind',['claude','codex','opencode','external'])
def test_harness_never_silently_ignores_platform_provider(kind):
    from machinepilot.runtime_providers.configuration import validate
    with pytest.raises(ConfigError,match='不消费平台 provider'):
        validate({'providers':{'chosen':{'kind':'ollama','model':'fixture'}},'runtimes':{'fixture':{'kind':kind,'provider':'chosen','argv':['fixture'] if kind=='external' else []}}})


def test_external_receives_selected_model_without_inventing_served_model(tmp_path):
    fake_cli(tmp_path,'external','request=json.load(sys.stdin);print(json.dumps({"output":{"summary":request["model"]}}))')
    result=invoke({'kind':'external','argv':[str(tmp_path/'external')],'model':'fixture-selected'},AgentRequest(task='fixture',output_schema=SCHEMA),{},tmp_path/'work')
    assert result.status=='success' and result.output['summary']=='fixture-selected',result
    assert result.model is None  # 请求模型不是服务端实际返回的模型证据。


def test_budget_exhaustion_does_not_execute_last_tool_or_switch_provider(tmp_path,monkeypatch):
    monkeypatch.setenv('MACH_FIXTURE_KEY','fixture')
    root=tmp_path/'files';root.mkdir();path=root/'note';path.write_text('content')
    request=AgentRequest(task='test',output_schema=SCHEMA,max_turns=1,allowed_tools=['read_file'],read_paths=[str(root)],allow_content=True)
    with provider(tool_path=path) as (spec,calls):
        result=invoke({'kind':'microagent','provider':'fixture'},request,{'fixture':spec},tmp_path/'work')
    assert result.status=='blocked' and len(calls)==1 and '轮数' in result.error

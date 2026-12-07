"""独立 Runtime-provider 示例，配置来自宿主受控环境，不读取平台全局配置。"""
import json
import os
import sys
from urllib.parse import urlsplit
from openai import OpenAI, DefaultHttpxClient

request = json.load(sys.stdin)
config = json.loads(os.environ['MACH_RUNTIME_CONFIG'])
parsed = urlsplit(config['base_url'])
if parsed.scheme not in {'http', 'https'} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
    raise ValueError('需要无凭据 HTTP(S) provider 地址')
if request.get('allowed_tools'):
    raise ValueError('示例只实现单轮 JSON，不支持宿主工具')
key = os.environ.get(config.get('api_key_env', ''))
local = parsed.hostname in {'127.0.0.1', 'localhost', '::1'}
if not key and not local:
    raise ValueError('远程 provider 缺少显式凭据引用')
client = OpenAI(base_url=config['base_url'], api_key=key or 'local-no-key', max_retries=0,
                timeout=request['timeout_seconds'], http_client=DefaultHttpxClient(proxy=None if local else 'http://127.0.0.1:7890', trust_env=False))
try:
    reply = client.chat.completions.create(model=config['model'], max_completion_tokens=request['max_output_tokens'],
        response_format={'type': 'json_object'}, messages=[{'role': 'system', 'content': '仅返回满足此 JSON Schema 的对象：' + json.dumps(request['output_schema'])},
        {'role': 'user', 'content': json.dumps({'task': request['task'], 'context': request['context']}, ensure_ascii=False)}])
finally:
    client.close()
choice = reply.choices[0]
if choice.finish_reason != 'stop' or choice.message.refusal:
    raise ValueError('未正常完成，不能使用部分输出')
print(json.dumps({'status': 'success', 'output': json.loads(choice.message.content), 'model': reply.model,
                  'usage': reply.usage.model_dump() if reply.usage else None, 'cost_usd': None}, ensure_ascii=False))

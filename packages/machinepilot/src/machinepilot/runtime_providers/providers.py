"""官方 SDK / 本地 Ollama 协议；模型地址与凭据引用由用户配置。"""
import json
import os
import re
from urllib.parse import urlsplit

from machinepilot.config import ConfigError
from machinepilot.process import ProcessCancelled


def endpoint(value):
    parsed = urlsplit(value)
    if parsed.scheme not in {'http', 'https'} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ConfigError('provider 地址必须是无凭据的 HTTP(S) URL')
    return parsed


def key_for(spec):
    name = spec.get('api_key_env')
    if name is None:
        return None
    if not re.fullmatch(r'[A-Z_][A-Z0-9_]{0,127}', name):
        raise ConfigError('api_key_env 不是合法环境变量引用')
    value = os.environ.get(name)
    if not value:
        raise ConfigError('provider 凭据引用尚未配置：' + name)
    return value


def cancelled(event):
    if event is not None and event.is_set():
        raise ProcessCancelled('Runtime 已取消，不继续调用模型')


def http_proxy(base):
    parsed = endpoint(base)
    if parsed.hostname in {'127.0.0.1', 'localhost', '::1'}:
        return None
    return 'http://127.0.0.1:7890'


def turn(spec, *, model, system, messages, tools, output_schema, tokens, timeout, cancel_event=None):
    cancelled(cancel_event)
    kind = spec.get('kind')
    if kind == 'anthropic':
        import anthropic
        base = spec.get('base_url', 'https://api.anthropic.com')
        client = anthropic.Anthropic(api_key=key_for(spec), base_url=base, max_retries=0, timeout=timeout,
                                     http_client=anthropic.DefaultHttpxClient(proxy=http_proxy(base), trust_env=False))
        kwargs = {'model': model, 'max_tokens': tokens, 'system': system, 'messages': messages}
        if tools:
            kwargs['tools'] = tools
        try:
            with client.messages.stream(**kwargs) as stream:
                for event in stream:
                    cancelled(cancel_event)
                response = stream.get_final_message()
        finally:
            client.close()
        if response.stop_reason not in {'end_turn', 'tool_use'}:
            raise ConfigError('Anthropic 未正常完成：' + str(response.stop_reason))
        calls = [{'id': block.id, 'name': block.name, 'arguments': block.input} for block in response.content if block.type == 'tool_use']
        text = ''.join(block.text for block in response.content if block.type == 'text')
        usage = response.usage.model_dump() if response.usage else None
        assistant = {'role': 'assistant', 'content': [block.model_dump(exclude_none=True) for block in response.content]}
        return {'text': text, 'calls': calls, 'assistant': assistant, 'usage': usage, 'model': response.model, 'tokens': usage.get('output_tokens') if usage else None}
    if kind == 'openai-compatible':
        from openai import OpenAI, DefaultHttpxClient
        base = spec.get('base_url', 'https://api.openai.com/v1')
        proxy = http_proxy(base)
        if key_for(spec) is None and proxy is not None:
            raise ConfigError('远程 OpenAI-compatible provider 需要明确 api_key_env 引用')
        client = OpenAI(api_key=key_for(spec) or 'local-no-key', base_url=base, max_retries=0, timeout=timeout,
                        http_client=DefaultHttpxClient(proxy=proxy, trust_env=False))
        kwargs = {'model': model, 'messages': [{'role': 'system', 'content': system}, *messages], 'max_completion_tokens': tokens}
        if tools:
            kwargs['tools'] = [{'type': 'function', 'function': {'name': tool['name'], 'description': tool['description'], 'parameters': tool['input_schema']}} for tool in tools]
        mode = spec.get('json_mode', 'json_object')
        if mode == 'json_schema':
            kwargs['response_format'] = {'type': 'json_schema', 'json_schema': {'name': 'machinepilot_result', 'schema': output_schema, 'strict': True}}
        elif mode == 'json_object':
            kwargs['response_format'] = {'type': 'json_object'}
        elif mode != 'prompt':
            raise ConfigError('未知 json_mode')
        try:
            response = client.chat.completions.create(**kwargs)
        finally:
            client.close()
        if len(response.choices) != 1:
            raise ConfigError('provider 未返回唯一完成项')
        choice = response.choices[0]
        message = choice.message
        if choice.finish_reason not in {'stop', 'tool_calls'} or message.refusal:
            raise ConfigError('provider 拒绝、超预算或没有正常结束')
        calls = [{'id': call.id, 'name': call.function.name, 'arguments': json.loads(call.function.arguments)} for call in message.tool_calls or []]
        usage = response.usage.model_dump() if response.usage else None
        assistant = message.model_dump(exclude_none=True, include={'role', 'content', 'tool_calls'})
        return {'text': message.content or '', 'calls': calls, 'assistant': assistant, 'usage': usage, 'model': response.model, 'tokens': usage.get('completion_tokens') if usage else None}
    if kind == 'ollama':
        import httpx
        base = spec.get('base_url', 'http://127.0.0.1:11434')
        proxy = http_proxy(base)
        if proxy is not None:
            raise ConfigError('原生 Ollama provider 只接受本机地址；远程请明确配置 OpenAI-compatible 协议')
        declarations = [{'type': 'function', 'function': {'name': tool['name'], 'description': tool['description'], 'parameters': tool['input_schema']}} for tool in tools]
        payload = {'model': model, 'messages': [{'role': 'system', 'content': system}, *messages], 'stream': False, 'options': {'num_predict': tokens}, 'format': output_schema}
        if declarations:
            payload['tools'] = declarations
        with httpx.Client(trust_env=False, timeout=timeout) as client:
            response = client.post(base.rstrip('/') + '/api/chat', json=payload)
            response.raise_for_status()
            if len(response.content) > 2 * 1024 * 1024:
                raise ConfigError('本地 provider 响应过大')
            value = response.json()
        if value.get('done') is not True or value.get('done_reason') not in {None, 'stop'}:
            raise ConfigError('本地 provider 未完整结束')
        message = value['message']
        calls = [{'id': str(i), 'name': call['function']['name'], 'arguments': call['function']['arguments']} for i, call in enumerate(message.get('tool_calls', []))]
        usage = {key: value[key] for key in ('prompt_eval_count', 'eval_count', 'total_duration') if key in value} or None
        return {'text': message.get('content', ''), 'calls': calls, 'assistant': message, 'usage': usage, 'model': value.get('model'), 'tokens': value.get('eval_count')}
    raise ConfigError('不支持的 model provider：' + str(kind))


def tool_results(kind, calls, values):
    if kind == 'anthropic':
        return [{'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': call['id'], 'content': json.dumps(value, ensure_ascii=False)} for call, value in zip(calls, values)]}]
    if kind == 'ollama':
        return [{'role': 'tool', 'tool_name': call['name'], 'content': json.dumps(value, ensure_ascii=False)} for call, value in zip(calls, values)]
    return [{'role': 'tool', 'tool_call_id': call['id'], 'content': json.dumps(value, ensure_ascii=False)} for call, value in zip(calls, values)]

"""持久 Runtime/provider Schema；凭据只允许引用，不保存明文。"""
import re
from typing import Literal
from pydantic import Field, field_validator
from machinepilot.core.models import Model
from machinepilot.config import ConfigError
from .providers import endpoint


class Provider(Model):
    kind: Literal['anthropic', 'openai-compatible', 'ollama']
    base_url: str | None = None
    model: str | None = None
    api_key_env: str | None = None
    json_mode: Literal['json_object', 'json_schema', 'prompt'] = 'json_object'

    @field_validator('base_url')
    @classmethod
    def address(cls, value):
        if value is not None:endpoint(value)
        return value

    @field_validator('api_key_env')
    @classmethod
    def reference(cls, value):
        if value is not None and not re.fullmatch(r'[A-Z_][A-Z0-9_]{0,127}', value):
            raise ValueError('凭据引用必须是环境变量名')
        return value


class Runtime(Model):
    kind: Literal['microagent', 'claude', 'claude-code', 'codex', 'opencode', 'external']
    provider: str | None = None
    model: str | None = None
    argv: list[str] = Field(default_factory=list, max_length=64)
    extension: str | None = Field(default=None, pattern=r'^smart-[a-z][a-z0-9-]{0,47}$')
    config: dict = Field(default_factory=dict)
    env_refs: list[str] = Field(default_factory=list, max_length=32)
    network: bool = False
    timeout_seconds: int = Field(default=120, ge=1, le=1800)
    max_turns: int = Field(default=8, ge=1, le=32)
    max_input_bytes: int = Field(default=131072, ge=1024, le=1048576)
    max_output_tokens: int = Field(default=4096, ge=128, le=16384)

    @field_validator('env_refs')
    @classmethod
    def references(cls, values):
        if any(not re.fullmatch(r'[A-Z_][A-Z0-9_]{0,127}', value) for value in values):
            raise ValueError('env_refs 只能包含环境变量名')
        return values


def validate(value):
    if set(value) != {'runtimes', 'providers'}:
        raise ConfigError('需要 runtimes/providers 两个映射')
    for collection in value.values():
        if not isinstance(collection, dict) or any(not re.fullmatch(r'[a-zA-Z][a-zA-Z0-9_-]{0,63}', name) for name in collection):
            raise ConfigError('Runtime/provider 标识格式错误')
    providers = {name: Provider.model_validate(spec).model_dump(exclude_none=True) for name, spec in value['providers'].items()}
    runtimes = {}
    for name, spec in value['runtimes'].items():
        runtime = Runtime.model_validate(spec)
        if runtime.kind == 'microagent' and runtime.provider not in providers:
            raise ConfigError('MicroAgent 引用了不存在的 provider：' + str(runtime.provider))
        if runtime.kind != 'microagent' and runtime.provider is not None:
            raise ConfigError('此 CLI/External Harness 不消费平台 provider；不能静默改用其默认服务。请选择 MicroAgent，或在 Runtime 扩展 config 中明确 endpoint/model/凭据引用。')
        if runtime.kind == 'external' and not runtime.argv and not runtime.extension:
            raise ConfigError('external Runtime 缺少 argv 或已安装 extension')
        if runtime.extension and runtime.argv:
            raise ConfigError('Runtime extension 与直接 argv 不能同时指定')
        runtimes[name] = runtime.model_dump(exclude_none=True)
    return {'runtimes': runtimes, 'providers': providers}

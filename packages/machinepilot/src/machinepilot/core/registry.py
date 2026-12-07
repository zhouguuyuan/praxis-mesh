"""文件是唯一配置源；旧引擎只提供视图，不复制策略。"""
import json
import os
import re
import tempfile
from pathlib import Path

import yaml

from machinepilot.config import ConfigError, atomic_json, read_json
from machinepilot.layout import Layout
from machinepilot.store import write_lock
from .models import Resource


class StrictLoader(yaml.SafeLoader):
    pass


def _mapping(loader, node, deep=False):
    pairs = loader.construct_pairs(node, deep=True)
    result = {}
    for key, value in pairs:
        if not isinstance(key, str) or key in result:
            raise ConfigError("YAML 字段必须为不重复的字符串")
        result[key] = value
    return result


StrictLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)


def read_yaml(path):
    text = Path(path).read_text()
    if len(text.encode()) > 2 * 1024 * 1024:
        raise ConfigError("配置超过 2MiB")
    value = yaml.load(text, Loader=StrictLoader)
    try:
        json.dumps(value, allow_nan=False)
    except (TypeError, ValueError, RecursionError) as error:
        raise ConfigError("配置必须是有限 JSON 兼容数据，不允许递归别名") from error
    return value


def atomic_yaml(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix='.' + path.name)
    try:
        with os.fdopen(fd, 'w') as stream:
            yaml.safe_dump(value, stream, allow_unicode=True, sort_keys=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


class Registry:
    def __init__(self, layout: Layout):
        self.layout = layout
        self.directory = layout.paths.config / 'resources'

    def filename(self, resource_id):
        if not re.fullmatch(r'[a-z][a-z0-9_-]{0,63}', resource_id):
            raise ConfigError('资源 id 格式不合法')
        return self.directory / (resource_id + '.yaml')

    def get(self, resource_id):
        path = self.filename(resource_id)
        if not path.is_file() or path.is_symlink():
            raise ConfigError('未找到平台资源；完整引擎资源请使用其命名空间入口')
        return Resource.model_validate(read_yaml(path))

    def list(self):
        return [self.get(path.stem) for path in sorted(self.directory.glob('*.yaml'))]

    def save(self, resource, *, create=False, expected_revision=None):
        resource = Resource.model_validate(resource)
        with write_lock(self.layout.paths.state / 'configuration'):
            path = self.filename(resource.id)
            if path.exists():
                current = self.get(resource.id)
                if create:
                    raise ConfigError('资源已经存在')
                if expected_revision is None or current.revision != expected_revision:
                    raise ConfigError('配置已变化，请重新加载后保存')
                resource.revision = current.revision + 1
            elif not create:
                raise ConfigError('资源不存在')
            if create and resource.enabled:
                raise ConfigError('新资源必须先以禁用状态登记')
            if resource.path:
                if resource.plugin == 'smart-git':
                    for current in self.list():
                        if current.id != resource.id and current.plugin == resource.plugin and current.path == resource.path:
                            raise ConfigError('该仓库已有平台资源 owner，不能建立第二条 Git 队列')
                from machinepilot.plugin_cli import resource_views
                for old in resource_views(self.layout.paths):
                    if old.get('path') and Path(old['path']).resolve() == Path(resource.path).resolve() and old['plugin'] == resource.plugin.removeprefix('smart-'):
                        raise ConfigError('此路径已有完整引擎 owner，不能建立第二条队列')
            atomic_yaml(path, resource.model_dump(mode='json'))
        return resource

    def runtimes(self):
        path = self.layout.paths.config / 'runtimes.yaml'
        return read_yaml(path) if path.exists() else {'runtimes': {}, 'providers': {}}

    def save_runtimes(self, value):
        if not isinstance(value, dict) or set(value) != {'runtimes', 'providers'} or not all(isinstance(v, dict) for v in value.values()):
            raise ConfigError('Runtime 配置需要 runtimes/providers 两个映射')
        # 只能存凭据引用；不将明文认证写入 API 可返回的配置。
        def secrets(data):
            if isinstance(data, dict):
                for key, item in data.items():
                    if key.lower() in {'api_key', 'token', 'password', 'auth_token'}:
                        raise ConfigError('只允许 api_key_env/password_env 等凭据引用')
                    secrets(item)
            elif isinstance(data, list):
                for item in data:
                    secrets(item)
        secrets(value)
        from machinepilot.runtime_providers.configuration import validate
        value = validate(value)
        with write_lock(self.layout.paths.state / 'configuration'):
            atomic_yaml(self.layout.paths.config / 'runtimes.yaml', value)

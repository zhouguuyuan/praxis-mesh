"""文件是唯一配置源；旧引擎只提供视图，不复制策略。"""
import json
import os
import re
import tempfile
from pathlib import Path

import yaml

from machinepilot.config import ConfigError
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
    limit = 2 * 1024 * 1024
    with Path(path).open('rb') as stream:
        content = stream.read(limit + 1)
    if len(content) > limit:
        raise ConfigError(f"配置超过 2MiB：{path}")
    try:
        text = content.decode('utf-8')
    except UnicodeDecodeError as error:
        raise ConfigError(f"配置必须使用 UTF-8 编码：{path}") from error
    try:
        value = yaml.load(text, Loader=StrictLoader)
    except (yaml.YAMLError, RecursionError) as error:
        mark = getattr(error, 'problem_mark', None)
        location = f"（第 {mark.line + 1} 行，第 {mark.column + 1} 列）" if mark else ''
        raise ConfigError(f"YAML 配置格式错误{location}：{path}") from error
    try:
        size = 0
        # 别名展开后仍有界，避免为验证先分配整个 JSON 字符串。
        for chunk in json.JSONEncoder(allow_nan=False, ensure_ascii=False).iterencode(value):
            size += len(chunk.encode('utf-8'))
            if size > limit:
                raise ConfigError(f"展开后的配置超过 2MiB：{path}")
    except ConfigError:
        raise
    except (TypeError, ValueError, RecursionError) as error:
        raise ConfigError(f"配置必须是有限 JSON 兼容数据，不允许递归别名：{path}") from error
    return value


def atomic_yaml(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix='.' + path.name)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            yaml.safe_dump(value, stream, allow_unicode=True, sort_keys=False)
            stream.flush()
            os.fsync(stream.fileno())
        # 用实际读取契约校验临时文件；失败时绝不替换已有配置。
        try:
            read_yaml(name)
        except ConfigError as error:
            raise ConfigError(f"配置未写入 {path}：{error}") from error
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
        resource = Resource.model_validate(read_yaml(path))
        if resource.id != resource_id:
            raise ConfigError(f'资源配置 id 与文件名不一致：{path}（期望 {resource_id}，实际 {resource.id}）')
        return resource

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
        from machinepilot.runtime_providers.configuration import validate
        path = self.layout.paths.config / 'runtimes.yaml'
        return validate(read_yaml(path)) if path.exists() else {'runtimes': {}, 'providers': {}}

    def save_runtimes(self, value):
        from machinepilot.runtime_providers.configuration import validate
        value = validate(value)
        with write_lock(self.layout.paths.state / 'configuration'):
            atomic_yaml(self.layout.paths.config / 'runtimes.yaml', value)

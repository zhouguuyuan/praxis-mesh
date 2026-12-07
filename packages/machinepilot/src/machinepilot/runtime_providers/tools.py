"""MicroAgent 的六个只读工具；逐调用授权、openat、防链接与累计字节预算。"""
import fnmatch
import json
import os
from pathlib import Path
import stat
import time

from jsonschema import Draft202012Validator
from machinepilot.config import ConfigError
from machinepilot.plugins.clean import directory, protected


PATH_SCHEMA = {'type': 'object', 'properties': {'path': {'type': 'string'}}, 'required': ['path'], 'additionalProperties': False}
SCHEMAS = {
    'list_directory': PATH_SCHEMA,
    'stat_file': PATH_SCHEMA,
    'read_file': {'type': 'object', 'properties': {'path': {'type': 'string'}, 'max_bytes': {'type': 'integer', 'minimum': 1, 'maximum': 16384}}, 'required': ['path'], 'additionalProperties': False},
    'search_files': {'type': 'object', 'properties': {'path': {'type': 'string'}, 'pattern': {'type': 'string', 'maxLength': 160}}, 'required': ['path', 'pattern'], 'additionalProperties': False},
    'get_resource_state': {'type': 'object', 'properties': {}, 'additionalProperties': False},
    'get_policy': {'type': 'object', 'properties': {}, 'additionalProperties': False},
}
DESCRIPTIONS = {'list_directory': '列举明确授权目录的有界元数据，不读取正文', 'stat_file': '读取明确授权普通对象的元数据', 'read_file': '在独立正文许可内读取有界 UTF-8 文本，不能读凭据', 'search_files': '在授权目录中按文件名搜索，不搜索正文', 'get_resource_state': '读取本资源宿主提供的状态', 'get_policy': '读取本资源的声明策略'}


class Tools:
    def __init__(self, request):
        self.request = request
        self.used_bytes = 0
        unknown = set(request.allowed_tools) - SCHEMAS.keys()
        if unknown:
            raise ConfigError('请求了不支持的工具：' + ','.join(sorted(unknown)))
        self.roots = []
        for root in request.read_paths:
            path = Path(root)
            if not path.is_absolute() or path.resolve() != path or str(path) == '/':
                raise ConfigError('工具授权路径必须是无链接的非根绝对路径')
            self.roots.append(path)

    def declarations(self):
        return [{'name': name, 'description': DESCRIPTIONS[name], 'input_schema': SCHEMAS[name]} for name in self.request.allowed_tools]

    def path(self, value):
        path = Path(value)
        if not path.is_absolute() or '..' in path.parts or path.resolve() != path:
            raise ConfigError('工具路径含链接或上跳')
        if not any(path == root or path.is_relative_to(root) for root in self.roots):
            raise ConfigError('工具路径超出本资源读取授权')
        if protected(path):
            raise ConfigError('工具不能读取凭据、数据库或受保护目录')
        return path

    def call(self, name, arguments):
        if name not in self.request.allowed_tools:
            raise ConfigError('Runtime 请求了未授权工具：' + name)
        Draft202012Validator(SCHEMAS[name]).validate(arguments)
        if name in {'get_resource_state', 'get_policy'}:
            value = self.request.context.get('_resource_state' if name == 'get_resource_state' else '_policy', {})
        else:
            path = self.path(arguments['path'])
            if name == 'stat_file':
                with directory(path.parent) as parent:
                    info = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
                if stat.S_ISLNK(info.st_mode):
                    raise ConfigError('不能读取链接对象')
                value = {'path': str(path), 'size': info.st_size, 'mtime_ns': info.st_mtime_ns, 'directory': stat.S_ISDIR(info.st_mode)}
            elif name == 'read_file':
                if not self.request.allow_content:
                    raise ConfigError('没有文件正文读取许可')
                with directory(path.parent) as parent:
                    fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
                    try:
                        info = os.fstat(fd)
                        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                            raise ConfigError('正文读取只接受单链接普通文件')
                        limit = min(arguments.get('max_bytes', 16384), self.request.max_input_bytes - self.used_bytes)
                        if limit < 1:
                            raise ConfigError('工具累计读取预算耗尽')
                        raw = os.read(fd, limit + 1)
                        if b'\0' in raw:
                            raise ConfigError('不能把二进制文件作为文本发送')
                        value = {'path': str(path), 'text': raw[:limit].decode('utf-8', errors='strict'), 'truncated': len(raw) > limit}
                    finally:
                        os.close(fd)
            else:
                deadline = time.monotonic() + 2
                matches, visited = [], 0
                stack = [path]
                while stack:
                    current = stack.pop()
                    with directory(current) as parent:
                        with os.scandir(parent) as entries:
                            for entry in entries:
                                visited += 1
                                if visited > 2000 or time.monotonic() > deadline:
                                    stack.clear(); break
                                child = current / entry.name
                                if entry.is_symlink() or protected(child):
                                    continue
                                info = entry.stat(follow_symlinks=False)
                                if name == 'list_directory' or fnmatch.fnmatchcase(entry.name, arguments['pattern']):
                                    matches.append({'path': str(child), 'size': info.st_size, 'directory': stat.S_ISDIR(info.st_mode)})
                                if len(matches) >= 200:
                                    stack.clear(); break
                                if name == 'search_files' and stat.S_ISDIR(info.st_mode):
                                    stack.append(child)
                    if name == 'list_directory':
                        break
                value = {'entries': matches, 'complete': visited <= 2000 and time.monotonic() <= deadline and len(matches) < 200}
        size = len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode())
        self.used_bytes += size
        if self.used_bytes > self.request.max_input_bytes:
            raise ConfigError('工具累计输入预算耗尽')
        return value

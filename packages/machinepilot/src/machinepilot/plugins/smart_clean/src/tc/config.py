"""版本化 JSON 登记真源。提案与已部署策略使用相同闭集字段。"""
import json
import math
import os
import re
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HOME = Path.home()
CONFIG = Path(os.environ.get('TC_REGISTRY', Path(os.environ.get('XDG_CONFIG_HOME', HOME / '.config')) / 'machinepilot/clean/registry.json'))
STATE = Path(os.environ.get('TC_STATE', Path(os.environ.get('XDG_STATE_HOME', HOME / '.local/state')) / 'machinepilot/clean'))
KINDS = ['directory', 'claude_sessions', 'claude_outputs', 'package_cache', 'legacy_gc', 'system', 'system_tmp']
# 仅显式启用的共享临时目录，不能泛化为任意系统路径。
SYSTEM_TMP_ROOTS = {'/tmp'}
# schema 与运行时类型校验共用这一份字段定义。
FIELDS = {
    'id': {'type': 'string', 'pattern': '^[a-z][a-z0-9-]{0,63}$'},
    'name': {'type': 'string', 'maxLength': 200},
    'kind': {'type': 'string', 'enum': KINDS},
    'root': {'type': 'string'},
    'enabled': {'type': 'boolean'},
    'retention_days': {'type': 'number', 'minimum': 0, 'maximum': 3650},
    'interval_hours': {'type': 'number', 'minimum': 1, 'maximum': 8760},
    'min_keep': {'type': 'integer', 'minimum': 0, 'maximum': 1000},
    'exclude': {'type': 'array', 'items': {'type': 'string'}},
    'patterns': {'type': 'array', 'items': {'type': 'string'}},
    'pinned_sessions': {'type': 'array', 'items': {'type': 'string'}},
    'layout': {'type': 'array', 'items': {'type': 'string'}},
    'action': {'type': 'string'},
    'origin': {'type': 'string', 'maxLength': 2000},
    'calendar': {'type': 'string', 'enum': ['daily-0330', 'six-hourly-17']},
    'one_shot': {'type': 'boolean'},
}
REQUIRED = ['id', 'name', 'kind', 'enabled']


def schema():
    return {'$schema': 'https://json-schema.org/draft/2020-12/schema', 'title': 'T-C Registry v1',
            'type': 'object', 'additionalProperties': False, 'required': ['version', 'policies'],
            'properties': {'version': {'const': 1}, 'port': {'type': 'integer', 'minimum': 1024, 'maximum': 65535},
                           'policies': {'type': 'array', 'items': {'type': 'object', 'additionalProperties': False,
                                                               'required': REQUIRED, 'properties': FIELDS}}}}


def _unique(pairs):
    obj = {}
    for k, v in pairs:
        if k in obj:
            raise ValueError('重复 JSON 键：' + k)
        obj[k] = v
    return obj


def parse(text):
    return json.loads(text, object_pairs_hook=_unique,
                      parse_constant=lambda value: (_ for _ in ()).throw(ValueError('非法数值：' + value)))


def claude_output_roots():
    """只接受两个精确宿主根；旧客户端全部退出并清除旧根后移除旧项。"""
    return {HOME / '.claude/AgentOS/tmp', HOME / '.local/share/praxismesh/tmp'}


def validate_policy(p):
    if not isinstance(p, dict) or set(p) - set(FIELDS) or set(REQUIRED) - set(p):
        raise ValueError('策略缺少必需字段或含未知字段；不允许 shell/代码字段')
    for key, value in p.items():
        spec = FIELDS[key]
        typ = spec['type']
        valid = {'string': isinstance(value, str), 'boolean': isinstance(value, bool),
                 'number': type(value) in (int, float), 'integer': type(value) is int,
                 'array': isinstance(value, list)}[typ]
        if not valid:
            raise ValueError(key + ' 类型错误')
        if typ in ('number', 'integer') and (not math.isfinite(value) or not spec.get('minimum', value) <= value <= spec.get('maximum', value)):
            raise ValueError(key + ' 超出允许范围')
        if typ == 'array' and (len(value) > 1000 or not all(isinstance(x, str) for x in value)):
            raise ValueError(key + ' 必须为有限字符串数组')
        if 'enum' in spec and value not in spec['enum']:
            raise ValueError(key + ' 取值不支持')
        if 'pattern' in spec and not re.fullmatch(spec['pattern'], value):
            raise ValueError(key + ' 格式错误')
        if typ == 'string' and (len(value) > spec.get('maxLength', 4096) or any(c in value for c in '\n\r\0')):
            raise ValueError(key + ' 太长或含控制字符')
    actions = {'package_cache': {'uv', 'pip', 'npm'}, 'legacy_gc': {'crypto-maintenance', 'crypto-coop'},
               'system': {'journal', 'syslog', 'snap', 'apt'}}
    if p['kind'] in actions and p.get('action') not in actions[p['kind']]:
        raise ValueError('不支持的固定动作')
    if p.get('calendar') and p['kind'] != 'legacy_gc':
        raise ValueError('特殊日历只用于迁移的既有任务')
    if p['kind'] == 'system_tmp':
        if p.get('root') not in SYSTEM_TMP_ROOTS or p.get('retention_days', 14) < 3:
            raise ValueError('系统临时目录只接受 /tmp，至少保留 3 天')
    if p['kind'] in {'directory', 'claude_sessions', 'claude_outputs', 'legacy_gc'}:
        root = Path(p.get('root', '')).expanduser()
        if not root.is_absolute() or root == HOME or root in HOME.parents or not root.is_relative_to(HOME):
            raise ValueError('需要 HOME 内的精确目录，不允许整个 HOME/系统根')
        if root.resolve() != root:
            raise ValueError('目录含符号链接或越界')
        if p['kind'] == 'claude_sessions' and root != HOME / '.claude/projects':
            raise ValueError('会话 adapter 只接受正式 projects 目录')
        if p['kind'] == 'claude_outputs' and root not in claude_output_roots():
            raise ValueError('输出 adapter 只接受正式临时目录')
        if p['kind'] == 'directory':
            protected = {'.ssh', '.gnupg', '.git', '.venv', 'venv', 'secret', 'secrets', 'memory',
                         'LocalHistory', 'scratch', 'scratches', '.claude', 'backup', 'backups', 'Archive', 'archive'}
            if protected.intersection(root.parts):
                raise ValueError('受保护的身份/业务/环境目录不能使用通用清理')
            if root.name in {'PycharmProjects', 'toolbox', '.config', '.local', '.cache', 'Documents', '下载', '图片'}:
                raise ValueError('范围过大，请选择具体日志/缓存子目录')
            if any((root / marker).exists() for marker in ('.git', 'pyproject.toml', 'package.json', 'CLAUDE.md')):
                raise ValueError('项目根不能作为普通缓存清理')
        if p['kind'] == 'legacy_gc' and not (root / 'tools/scripts/project_cleanup.py').is_file():
            raise ValueError('领域 GC 的原入口不存在')
        p['root'] = str(root)
    for relative in p.get('layout', []):
        if Path(relative).is_absolute() or '..' in Path(relative).parts:
            raise ValueError('layout 必须为根内相对路径')
    return p


def validate(data):
    if not isinstance(data, dict) or set(data) - {'version', 'port', 'policies'}:
        raise ValueError('登记表格式不支持')
    if type(data.get('version')) is not int or data['version'] != 1 or not isinstance(data.get('policies'), list):
        raise ValueError('需要 version=1 和 policies 数组')
    if type(data.get('port', 8787)) is not int or not 1024 <= data.get('port', 8787) <= 65535:
        raise ValueError('本机端口无效')
    ids = set()
    for p in data['policies']:
        validate_policy(p)
        if p['id'] in ids:
            raise ValueError('重复策略 id：' + p['id'])
        ids.add(p['id'])
    if len(ids) > 200:
        raise ValueError('单机策略数超过200，请缩小范围')
    roots = [(Path(p['root']), p['id']) for p in data['policies'] if p['enabled'] and p['kind'] in {'directory', 'claude_sessions', 'claude_outputs'}]
    for i, (a, aid) in enumerate(roots):
        for b, bid in roots[i + 1:]:
            if a.is_relative_to(b) or b.is_relative_to(a):
                raise ValueError('启用策略目录重叠：' + aid + '/' + bid)
    return data


def load(path=CONFIG):
    return validate(parse(Path(path).read_text()))


def atomic_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix='.' + path.name)
    try:
        with os.fdopen(fd, 'w') as f:
            json.dump(data, f, ensure_ascii=False, indent=2, allow_nan=False)
            f.write('\n')
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def save(data, path=CONFIG):
    atomic_json(path, validate(data))

"""独立 JSON 插件示例：无需导入平台内部模块。"""
import json
import os
import sys

request = json.load(sys.stdin)
resource = request['resource']
operation = request['operation']
try:
    entries = []
    limit = resource['policy'].get('limit', 1000)
    with os.scandir(resource['path']) as values:
        for item in values:
            if len(entries) >= limit:
                raise ValueError('目录对象超过登记预算；不把部分结果当完整计数')
            if not item.is_symlink():
                entries.append({'name': item.name, 'directory': item.is_dir(follow_symlinks=False)})
    facts = {'entries': entries, 'count': len(entries), 'content_read': False}
    if operation == 'discover':
        result = facts
    elif operation == 'plan':
        result = {'resource_id': resource['id'], 'plugin': resource['plugin'], 'action': request.get('action', 'operate'),
                  'configuration': resource, 'snapshot': facts, 'actions': [{'type': 'count-metadata'}], 'required_permissions': [], 'warnings': [], 'status': 'ready'}
    elif operation == 'execute':
        if not resource['enabled']:
            raise ValueError('资源尚未启用')
        result = {'status': 'success', 'message': '真实目录元数据计数完成', 'data': facts, 'undo_available': False}
    else:
        raise ValueError('此示例不支持该操作')
    print(json.dumps({'ok': True, 'result': result}, ensure_ascii=False))
except Exception as error:
    print(json.dumps({'ok': False, 'error': str(error)}, ensure_ascii=False))
    raise SystemExit(1)

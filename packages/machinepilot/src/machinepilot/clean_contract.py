"""旧 Clean Web 与统一 API 共用的无副作用请求校验，不依赖平台 extras。"""

def validate_request(path,body):
    if not isinstance(body,dict):raise ValueError('需要 JSON 对象')
    if path in {'/api/preview','/api/run'}:
        ids=body.get('ids')
        if not isinstance(ids,list) or not 1<=len(ids)<=256 or not all(isinstance(value,str) and value for value in ids):
            raise ValueError('需要1至256个非空策略 id')
    elif path in {'/api/toggle','/api/save'}:
        if not isinstance(body.get('id'),str) or not body['id']:raise ValueError('需要策略 id')
        if path=='/api/toggle' and type(body.get('enabled')) is not bool:raise ValueError('enabled 必须为布尔值')
        if path=='/api/save' and not isinstance(body.get('policy'),dict):raise ValueError('需要策略对象')
    elif path=='/api/enroll':
        if not isinstance(body.get('root'),str) or not body['root'].startswith('/'):raise ValueError('需要绝对目录路径')
        if 'register' in body and type(body['register']) is not bool:raise ValueError('register 必须为布尔值')
    else:raise ValueError('不支持的 Clean 兼容操作')

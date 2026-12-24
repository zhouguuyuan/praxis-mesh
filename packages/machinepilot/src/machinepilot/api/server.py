"""只接受回环 Host/同源操作；无任意 shell、文件读取或隐式授权接口。"""
import asyncio
import json
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import Field, ValidationError
from starlette.concurrency import run_in_threadpool

from machinepilot.config import ConfigError, read_json
from machinepilot.core.application import Application
from machinepilot.core.models import Model, Resource, Settings, validation_details
from machinepilot.core.state import State
from machinepilot.layout import Layout
from machinepilot.store import BusyError


def _security_headers(path):
    legacy = path in {'/legacy/clean', '/legacy/clean/'}
    csp = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'" if legacy else "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
    return {'cache-control': 'no-store', 'x-content-type-options': 'nosniff',
            'referrer-policy': 'no-referrer', 'content-security-policy': csp}


class LocalBoundary:
    def __init__(self, app, token):
        self.app, self.token = app, token

    async def __call__(self, scope, receive, send):
        if scope['type'] == 'lifespan':
            await self.app(scope, receive, send)
            return
        if scope['type'] != 'http':
            await send({'type': 'websocket.close', 'code': 1008})
            return
        headers = {key.lower(): value.decode('latin1') for key, value in scope['headers']}
        host = headers.get(b'host', '')
        try:
            parsed = urlsplit('http://' + host)
            valid = parsed.hostname in {'127.0.0.1', 'localhost', '::1'} and not parsed.username and not parsed.password and not parsed.path and not parsed.query and not parsed.fragment
            _ = parsed.port  # 校验端口范围；属性访问可能抛出 ValueError。
        except ValueError:
            valid = False
        if not valid:
            await JSONResponse({'error': '仅接受回环 Host'}, 403)(scope, receive, send)
            return
        origin = headers.get(b'origin')
        expected = scope.get('scheme', 'http') + '://' + host
        if origin is not None and origin != expected:
            await JSONResponse({'error': '拒绝跨源请求'}, 403)(scope, receive, send)
            return
        if scope['method'] not in {'GET', 'HEAD', 'OPTIONS'}:
            legacy=scope['path'] in {'/api/preview','/api/run','/api/toggle','/api/save','/api/enroll'}
            supplied = headers.get(b'x-mach-csrf', headers.get(b'x-tc-token','') if legacy else '')
            if legacy and headers.get(b'content-type','').split(';')[0]!='application/json':
                await JSONResponse({'error':'Clean 兼容操作需要 JSON'},415)(scope,receive,send)
                return
            if origin != expected or not secrets.compare_digest(supplied.encode('latin1'), self.token.encode('ascii')):
                await JSONResponse({'error': '操作需要同源页面的 CSRF 凭据'}, 403)(scope, receive, send)
                return
            chunks, size = [], 0
            while True:
                message = await receive()
                if message['type'] == 'http.disconnect':
                    return
                body = message.get('body', b'')
                size += len(body)
                if size > 1024 * 1024:
                    await JSONResponse({'error': '请求超过 1 MiB'}, 413)(scope, receive, send)
                    return
                chunks.append(body)
                if not message.get('more_body'):
                    break
            delivered = False
            original_receive = receive
            async def buffered_receive():
                nonlocal delivered
                if delivered:
                    return await original_receive()
                delivered = True
                return {'type': 'http.request', 'body': b''.join(chunks), 'more_body': False}
            receive = buffered_receive
        async def secured_send(message):
            if message['type'] == 'http.response.start':
                message['headers'] = list(message.get('headers', [])) + [
                    (key.encode('ascii'), value.encode('ascii'))
                    for key, value in _security_headers(scope['path']).items()]
            await send(message)
        await self.app(scope, receive, secured_send)


class SaveResource(Model):
    resource: Resource
    revision: int | None = None


class Toggle(Model):
    enabled: bool
    revision: int | None = None


class RunRequest(Model):
    preview_id: str | None = None
    action: str = 'operate'
    plan: dict | None = None
    source_run: str | None = None


class ProposalTarget(Model):
    id: str
    name: str
    policy: dict


class AcceptStructure(Model):
    directories: list[str]
    confirm: Literal[True]


class Propose(Model):
    phase: Literal['bootstrap', 'reconcile'] = 'bootstrap'


class Install(Model):
    source: str
    ref: str | None = None
    grant: list[str] = Field(default_factory=list)


class Probe(Model):
    network_check: Literal[True]


class PluginAction(Model):
    action: str


def create_app(layout=None, *, application=None, start_scheduler=False, static_dir=None):
    service = application or Application(layout or Layout.resolve())
    token = secrets.token_urlsafe(32)

    @asynccontextmanager
    async def lifespan(app):
        if start_scheduler:
            from machinepilot.core.scheduler import AutomationScheduler
            service.scheduler = AutomationScheduler(service)
            service.scheduler.start()
        try:
            yield
        finally:
            await run_in_threadpool(service.close)

    app = FastAPI(title='MachinePilot', docs_url=None, redoc_url=None, lifespan=lifespan)
    app.state.service = service
    app.add_middleware(LocalBoundary, token=token)

    @app.exception_handler(Exception)
    async def internal_error(request, error):
        # 最外层错误处理绕过 LocalBoundary 的发送包装，仍须附加同一安全头。
        # Starlette 发送响应后会继续抛出异常，保留 ASGI 服务日志，不回显原始异常。
        return JSONResponse({'error': '服务内部错误，请查看本机服务日志并核对操作结果'}, 500,
                            headers=_security_headers(request.url.path))

    @app.exception_handler(BusyError)
    async def busy(request, error):
        return JSONResponse({'error': str(error)}, 409)

    @app.exception_handler(ConfigError)
    @app.exception_handler(ValueError)
    @app.exception_handler(RuntimeError)
    @app.exception_handler(OSError)
    async def failure(request, error):
        return JSONResponse({'error': str(error)}, 400)

    @app.exception_handler(ValidationError)
    @app.exception_handler(RequestValidationError)
    async def invalid(request, error):
        # 只返回字段与原因，不把整个资源、配置或凭据输入回显给页面。
        details = validation_details(error)
        return JSONResponse({'error': '参数不符合 Schema', 'details': details}, 422)

    @app.get('/api/session')
    def session():
        return {'csrf_token': token, 'api_version': 1}

    @app.get('/legacy/clean')
    @app.get('/legacy/clean/')
    def legacy_clean_page():
        return FileResponse(Path(__file__).resolve().parents[1]/'plugins/smart_clean/src/tc/web.html')

    @app.get('/api/state')
    def legacy_clean_state():
        return {**service.clean_snapshot(),'token':token}

    @app.post('/api/preview',status_code=202)
    @app.post('/api/run',status_code=202)
    @app.post('/api/toggle',status_code=202)
    @app.post('/api/save',status_code=202)
    @app.post('/api/enroll',status_code=202)
    def legacy_clean_request(request:Request,body:dict):
        return service.clean_request(request.url.path,body)

    @app.get('/api/overview')
    def overview():
        return service.overview()

    @app.get('/api/resources')
    def resources():
        return {'resources': service.resources()}

    @app.post('/api/resources')
    def create_resource(body: SaveResource):
        return service.save(body.resource.model_dump(mode='json'), create=True)

    @app.get('/api/resources/{resource_id:path}/schema')
    def resource_schema(resource_id: str):
        value = service.get(resource_id)
        if value['origin'] != 'platform':
            return {'managed_by': 'existing-engine', 'editable': False}
        return read_json(service.catalog.directory(value['plugin'], require_enabled=False) / 'policy.schema.json')

    @app.post('/api/resource/{resource_id:path}/save')
    def save_resource(resource_id: str, body: SaveResource):
        if body.resource.id != resource_id:
            raise ConfigError('资源 id 不匹配')
        return service.save(body.resource.model_dump(mode='json'), revision=body.revision)

    @app.post('/api/resource/{resource_id:path}/enabled')
    def enabled(resource_id: str, body: Toggle):
        return service.enabled(resource_id, body.enabled, body.revision)

    @app.post('/api/resource/{resource_id:path}/discover')
    def discover(resource_id: str):
        return service.discover(resource_id)

    @app.post('/api/resource/{resource_id:path}/proposal/{index}')
    def register_proposal(resource_id: str, index: int, body: ProposalTarget):
        return service.register_proposal(resource_id, index, body.id, body.name, body.policy)

    @app.post('/api/resource/{resource_id:path}/accept-structure')
    def accept_structure(resource_id: str, body: AcceptStructure):
        resource = service.registry.get(resource_id)
        if resource.plugin != 'smart-clean':
            raise ConfigError('此资源不支持清理目录结构批准')
        result = service.executor.call(resource, 'accept-structure', directories=body.directories)
        with State(service.layout.paths.state) as state:
            state.set('preview:' + resource_id, None)
        return result

    @app.post('/api/resource/{resource_id:path}/propose')
    def propose(resource_id: str, body: Propose):
        return service.propose(resource_id, body.phase)

    @app.post('/api/resource/{resource_id:path}/plan')
    def plan(resource_id: str, body: RunRequest):
        return service.plan(resource_id, body.action)

    @app.post('/api/resource/{resource_id:path}/run')
    def run(resource_id: str, body: RunRequest):
        if body.plan is None and body.preview_id is None and body.source_run is None:
            raise ConfigError('先取得并核对当前预览，再递交 preview_id；撤销需 source_run')
        return service.submit(resource_id, **body.model_dump())

    @app.get('/api/automations')
    def automations():
        return {'automations': service.automations()}

    @app.get('/api/plugins')
    def plugins():
        return {'plugins': service.catalog.list()}

    @app.get('/api/plugins/{plugin_id}/schema')
    def plugin_schema(plugin_id: str):
        return read_json(service.catalog.directory(plugin_id, require_enabled=False) / 'policy.schema.json')

    @app.post('/api/plugins/install')
    def install(body: Install):
        return service.catalog.install(body.source, ref=body.ref, grant=body.grant)

    @app.post('/api/plugins/{plugin_id}/action')
    def plugin_action(plugin_id: str, body: PluginAction):
        return service.plugin_action(plugin_id, body.action)

    @app.post('/api/engines/git/{action}')
    def git_control(action: str):
        if action not in {'pause', 'resume'}:
            raise ConfigError('仅支持现役 Git 引擎暂停/恢复')
        return service.bridge.invoke('git', [action])

    @app.get('/api/marketplace')
    def marketplace():
        index = Path(__file__).resolve().parents[1] / 'marketplace/index.json'
        return read_json(index) if index.exists() else {'entries': [], 'public_registry': False, 'message': '可从明确的本地目录或 GitHub 固定版本安装；未连接公共市场'}

    @app.get('/api/packs/{plugin_id}')
    def pack(plugin_id: str):
        return service.catalog.policy_pack(plugin_id)

    @app.post('/api/packs/{plugin_id}/register')
    def register_pack(plugin_id: str):
        proposal = service.catalog.policy_pack(plugin_id)
        registered = []
        for value in proposal['resources']:
            try:
                registered.append(service.save(value, create=True))
            except (OSError, ValueError, RuntimeError) as error:
                return {'status': 'partial' if registered else 'blocked', 'resources': registered, 'error': str(error), 'enabled': False}
        return {'status': 'success', 'resources': registered, 'enabled': False}

    @app.get('/api/runtimes')
    def runtimes():
        return service.runtimes()

    @app.put('/api/runtimes')
    def save_runtimes(body: dict):
        service.registry.save_runtimes(body)
        return service.runtimes()

    @app.post('/api/providers/{name}/probe')
    def probe_provider(name:str,body:Probe):
        return service.probe_provider(name)

    @app.get('/api/activity')
    def activity(limit: int = Query(100, ge=1, le=500)):
        return {'activity': service.history(limit)}

    @app.get('/api/runs/{run_id}')
    def run_details(run_id: str):
        return service.run(run_id)

    @app.post('/api/runs/{run_id}/cancel')
    def cancel(run_id: str):
        return service.executor.cancel(run_id)

    @app.get('/api/metrics/{resource_id}')
    def metrics(resource_id: str, limit: int = Query(120, ge=1, le=1440)):
        service.get(resource_id)
        with State(service.layout.paths.state) as state:
            return {'measurements': state.measurements(resource_id, limit)}

    @app.get('/api/system/deployment')
    def deployment_status(request: Request):
        from machinepilot.deployment import snapshot
        return snapshot(service.layout, port=request.url.port or 8787, probe=False)

    @app.get('/api/settings')
    def settings():
        return service.settings()

    @app.put('/api/settings')
    def save_settings(body: Settings):
        return service.save_settings(body.model_dump())

    @app.get('/api/events')
    async def events():
        async def stream():
            previous = None
            while True:
                values = await run_in_threadpool(service.history, 30)
                payload = json.dumps(values, ensure_ascii=False, allow_nan=False)
                if payload != previous:
                    yield 'event: activity\ndata: ' + payload + '\n\n'
                    previous = payload
                else:
                    yield ': heartbeat\n\n'
                await asyncio.sleep(2)
        return StreamingResponse(stream(), media_type='text/event-stream', headers={'X-Accel-Buffering': 'no'})

    root = Path(static_dir) if static_dir else Path(__file__).resolve().parents[1] / 'static'
    if (root / 'assets').is_dir():
        app.mount('/assets', StaticFiles(directory=root / 'assets'), name='assets')

    @app.get('/{page:path}')
    def console(page: str):
        if page.startswith('api/'):
            raise HTTPException(404, '接口不存在')
        if not (root / 'index.html').is_file():
            raise HTTPException(503, '控制台尚未构建；运行 frontend 的 npm run build')
        return FileResponse(root / 'index.html')

    return app

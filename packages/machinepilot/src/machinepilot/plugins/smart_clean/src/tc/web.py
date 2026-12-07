"""仅回环地址、同源写入；耗时操作不占用页面请求线程。"""
import json
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from machinepilot.clean_contract import validate_request

from . import config
from .engine import Blocked
from .runner import exclusive, state, system_install_state

PAGE = Path(__file__).with_name('web.html')


def snapshot():
    from .deploy import next_attempt
    data, results = config.load(config.CONFIG), state()
    return {'registry': data, 'results': results,
            'next_attempts': {p['id']: next_attempt(p, results) for p in data['policies']},
            'system_installed': system_install_state()}


def operation(path, body):
    validate_request(path,body)
    from .management import change, enqueue
    if path in {'/api/preview', '/api/run'}:
        return enqueue(body['ids'],path=='/api/run')
    if path=='/api/toggle':return change(body['id'],enabled=body['enabled'])
    if path=='/api/save':return change(body['id'],replacement=body['policy'])
    if path=='/api/enroll':
        from .enroll import inspect
        proposal=inspect(Path(body['root']))
        if body.get('register'):
            if 'proposal' not in proposal:raise ValueError('目录被保护，不能登记')
            with exclusive():
                data=config.load(config.CONFIG)
                data['policies'].append(proposal['proposal'])
                config.save(data,config.CONFIG)
            proposal['registered_disabled']=True
        return proposal
    raise ValueError('接口不存在')


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address):
        super().__init__(address, Handler)
        self.token = secrets.token_urlsafe(32)
        self.job = {'status': 'idle'}
        self.job_lock = threading.Lock()

    def submit(self, action):
        with self.job_lock:
            if self.job['status'] == 'running':
                raise Blocked('当前有管理操作在运行，请等待结果')
            self.job = {'status': 'running', 'at': time.time()}
        def work():
            try:
                value = action()
                result = {'status': 'finished', 'result': value}
            except Exception as exc:
                result = {'status': 'failed', 'error': str(exc)}
            with self.job_lock:
                self.job = result
        threading.Thread(target=work, daemon=True).start()
        return {'status': 'running'}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        # 不把目录、JSON、token 或请求正文写入日志。
        pass

    def allowed(self, write=False):
        host = '127.0.0.1:' + str(self.server.server_port)
        if self.headers.get('Host') != host:
            return False
        if write and (self.headers.get('Origin') != 'http://' + host or
                      self.headers.get('X-TC-Token') != self.server.token or
                      self.headers.get_content_type() != 'application/json'):
            return False
        return True

    def reply(self, code, value, html=False):
        raw = value.encode() if html else json.dumps(value, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'text/html; charset=utf-8' if html else 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(raw)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if not self.allowed():
            return self.reply(403, {'error': '仅接受本机同源请求'})
        try:
            if self.path == '/':
                return self.reply(200, PAGE.read_text(), html=True)
            if self.path == '/api/state':
                return self.reply(200, {**snapshot(), 'token': self.server.token, 'job': self.server.job})
            self.reply(404, {'error': '接口不存在'})
        except (OSError, ValueError) as exc:
            self.reply(500, {'error': str(exc)})

    def do_POST(self):
        if not self.allowed(write=True):
            return self.reply(403, {'error': '写入需要正确的本机 Origin 和防跨站 token'})
        try:
            n = int(self.headers.get('Content-Length', 0))
            if not 0 < n <= 131072:
                raise ValueError('请求体必须为1至128KiB')
            body = config.parse(self.rfile.read(n).decode())
            if not isinstance(body, dict):
                raise ValueError('需要 JSON 对象')
            if self.path in {'/api/preview','/api/run','/api/toggle','/api/save','/api/enroll'}:
                validate_request(self.path,body)
                return self.reply(202,self.server.submit(lambda:operation(self.path,body)))
            self.reply(404, {'error': '接口不存在'})
        except (KeyError, OSError, ValueError, RuntimeError) as exc:
            self.reply(400, {'error': str(exc)})


def serve():
    port = config.load(config.CONFIG).get('port', 8787)
    with Server(('127.0.0.1', port)) as server:
        server.serve_forever()

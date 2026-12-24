"""资源专属有界 Unix RPC；回调定义唯一许可操作，不提供 shell。"""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import socket
import socketserver
import tempfile
import threading

from machinepilot.config import ConfigError


@contextmanager
def endpoint(callback, *, prefix, request_limit, response_limit, timeout, on_close=None):
    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            self.request.settimeout(timeout)
            try:
                raw=self.rfile.readline(request_limit+1)
                if len(raw)>request_limit:raise ConfigError('资源接口请求超过预算')
                reply={'ok':True,'result':callback(json.loads(raw))}
            except Exception as error:
                reply={'ok':False,'error':str(error) if isinstance(error,ConfigError) else '资源接口未完成：'+type(error).__name__}
            data=json.dumps(reply,ensure_ascii=False,allow_nan=False).encode()+b'\n'
            if len(data)>response_limit:data=b'{"ok":false,"error":"RPC response exceeds budget"}\n'
            try:self.wfile.write(data)
            except (BrokenPipeError,ConnectionResetError):pass
    with tempfile.TemporaryDirectory(prefix=prefix,dir=os.environ.get('MACH_RPC_DIR')) as temporary:
        path=Path(temporary)/'socket'
        server=socketserver.UnixStreamServer(str(path),Handler)
        path.chmod(0o600)
        thread=threading.Thread(target=server.serve_forever,kwargs={'poll_interval':.05},daemon=True)
        thread.start()
        try:yield path
        finally:
            if on_close:on_close()
            server.shutdown();server.server_close();thread.join(timeout=timeout)


def call(path, value, *, request_limit, response_limit, timeout):
    data=json.dumps(value,ensure_ascii=False,allow_nan=False).encode()+b'\n'
    if len(data)>request_limit:raise ConfigError('资源接口请求超过预算')
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as client:
        client.settimeout(timeout);client.connect(str(path));client.sendall(data)
        with client.makefile('rb') as stream:raw=stream.readline(response_limit+1)
    if len(raw)>response_limit:raise ConfigError('资源接口响应超过预算')
    value=json.loads(raw)
    if not value.get('ok'):raise ConfigError(value.get('error','资源接口没有返回成功'))
    return value['result']

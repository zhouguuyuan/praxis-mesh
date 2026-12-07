import json
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import sys
import threading

import pytest

from machinepilot.config import ConfigError,atomic_json
from machinepilot.layout import Layout
from machinepilot.platform_cli import dispatch,live_read


def test_cli_observes_real_daemon_and_refuses_other_layout(tmp_path,capsys):
    layout=Layout.resolve(tmp_path/'control')
    config=str(layout.paths.config)
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_GET(self):
            value={'paths':{'config':config},'scheduler':{'running':True}} if self.path=='/api/settings' else {'version':'0.3.0','scheduler':{'running':True},'resources':{'total':9}}
            payload=json.dumps(value).encode();self.send_response(200);self.send_header('Content-Length',str(len(payload)));self.end_headers();self.wfile.write(payload)
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    settings={'version':1,'enabled':True,'python':sys.executable,'port':server.server_port}
    atomic_json(layout.paths.config/'console.json',settings)
    try:
        assert dispatch(['console','status'],layout)==0
        result=json.loads(capsys.readouterr().out)
        assert result['scheduler']['running'] is True and result['resources']['total']==9
        config='/not-the-same-layout'
        with pytest.raises(ConfigError,match='不是当前配置'):live_read(layout,'/api/overview')
    finally:server.shutdown();server.server_close();thread.join(timeout=5)
    with pytest.raises(ConfigError,match='后台状态未知'):live_read(layout,'/api/overview')


def test_no_deployment_has_no_inferred_external_status(tmp_path):
    assert live_read(Layout.resolve(tmp_path/'control'),'/api/overview') is None

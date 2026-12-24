"""本机真实 HTTP 请求验证，不开放外网。"""
import http.client
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str((Path(__file__).resolve().parents[2] / 'src/machinepilot/plugins/smart_clean')/'src'))
from tc import config, web
from tc.web import Server


class WebTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(dir='/tmp')
        root=Path(self.tmp.name)
        self.registry=root/'registry.json'
        config.atomic_json(self.registry,{'version':1,'policies':[]})
        self.patches=[patch.object(config,'CONFIG',self.registry),patch.object(config,'STATE',root/'state')]
        for p in self.patches:
            p.start()
        self.server=Server(('127.0.0.1',0))
        self.port=self.server.server_port
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def request(self,method,path,body=None,headers=None):
        conn=http.client.HTTPConnection('127.0.0.1',self.port,timeout=5)
        conn.request(method,path,body=body,headers=headers or {})
        r=conn.getresponse()
        result=(r.status,r.read().decode(),dict(r.getheaders()))
        conn.close()
        return result

    def test_page_and_state(self):
        code,text,headers=self.request('GET','/')
        self.assertEqual(code,200)
        self.assertIn('清理工作台',text)
        self.assertIn("frame-ancestors 'none'",headers['Content-Security-Policy'])
        for value in (True, False, None):
            with self.subTest(system_installed=value), patch.object(web,'system_install_state',return_value=value):
                code,text,_=self.request('GET','/api/state')
                self.assertEqual(code,200)
                self.assertEqual(json.loads(text)['token'],self.server.token)
                self.assertIs(json.loads(text)['system_installed'],value)

    def test_host_origin_and_token_rejected(self):
        self.assertEqual(self.request('GET','/api/state',headers={'Host':'attacker.invalid'})[0],403)
        base={'Content-Type':'application/json','Origin':'http://127.0.0.1:'+str(self.port),'X-TC-Token':self.server.token}
        for changed in ({'Origin':'https://attacker.invalid'},{'X-TC-Token':'bad'}):
            self.assertEqual(self.request('POST','/api/toggle','{}',{**base,**changed})[0],403)
        self.assertEqual(self.request('POST','/api/toggle','{}',base)[0],400)


if __name__=='__main__':
    unittest.main()

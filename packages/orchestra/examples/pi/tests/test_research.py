"""Offline regression: installed SDK + HTTPX mock, no credentials or socket."""
import asyncio
import json
import runpy
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

helper = Path(__file__).resolve().parents[1] / 'public_research.py'
api = runpy.run_path(str(helper))
name = 'web_search_exa'
marker = 'untrusted-reply-do-not-print'
tool = {'name': name, 'inputSchema': {'type': 'object', 'required': ['query', 'objective']}}


class Research(unittest.IsolatedAsyncioTestCase):
    async def exercise(self, reply=None, pages=None):
        calls = []
        cursors = []
        async def endpoint(request):
            self.assertEqual(str(request.url), api['ENDPOINTS'][name])
            self.assertNotIn('authorization', request.headers)
            msg = json.loads(request.content)
            method = msg['method']
            if method == 'initialize':
                data = {'protocolVersion': msg['params']['protocolVersion'], 'capabilities': {'tools': {}},
                        'serverInfo': {'name': 'fixture', 'version': '1'}}
            elif method == 'notifications/initialized':
                return httpx.Response(202)
            elif method == 'tools/list':
                cursor = msg.get('params', {}).get('cursor')
                cursors.append(cursor)
                data = pages[cursor] if pages is not None else {'tools': [tool]}
            else:
                self.assertEqual(method, 'tools/call')
                calls.append(msg['params'])
                if isinstance(reply, httpx.Response):
                    return reply
                if isinstance(reply, Exception):
                    raise reply
                if 'error' in reply:
                    return httpx.Response(200, json={'jsonrpc':'2.0', 'id':msg['id'], **reply})
                data = reply
            return httpx.Response(200, json={'jsonrpc':'2.0', 'id':msg['id'], 'result':data})
        client = httpx.AsyncClient(transport=httpx.MockTransport(endpoint), trust_env=False)
        with patch.object(httpx, 'AsyncClient', return_value=client) as constructor:
            try:
                data = await asyncio.wait_for(api['run'](*api['prepare']({'tool':name,'query':'public'})), 3)
            except Exception as error:
                data = 'ERROR: ' + api['fault'](error)
                self.assertNotIn(marker, data)
            constructor.assert_called_once_with(proxy='http://127.0.0.1:7890', trust_env=False,
                                                 follow_redirects=False, timeout=25)
        if calls:
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0]['name'], name)
            self.assertTrue(calls[0]['arguments']['objective'])
        return data, cursors

    async def test_paged(self):
        data, cursors = await self.exercise({'content':[{'type':'text','text':'ok'}]},
            {None:{'tools':[], 'nextCursor':'more'}, 'more':{'tools':[tool]}})
        self.assertEqual((data,cursors), ('ok',[None,'more']))

    async def test_discovery_errors(self):
        self.assertIn('未提供', (await self.exercise(pages={None:{'tools':[]}}))[0])
        repeated = {'tools':[], 'nextCursor':'again'}
        data, cursors = await self.exercise(pages={None:repeated,'again':repeated})
        self.assertIn('游标重复', data)
        self.assertEqual(cursors, [None,'again'])

    async def test_structured(self):
        data,_ = await self.exercise({'content':[], 'structuredContent':{'sources':['ok']}})
        self.assertEqual(json.loads(data), {'sources':['ok']})

    async def test_failures(self):
        for reply, expected in [
            ({'content':[]}, '未返回'),
            ({'isError':True, 'content':[{'type':'text','text':marker}]}, '上游工具执行失败'),
            ({'isError':True, 'content':[{'type':'text','text':"You've hit Exa's free MCP rate limit. "+marker}]}, '限流'),
            ({'error':{'code':-32000, 'message':'forbidden '+marker}}, '拒绝匿名访问'),
            (httpx.Response(429, headers={'Retry-After':'27'}), '27 秒'),
            (httpx.Response(429, headers={'Retry-After':marker}), 'HTTP 429'),
            (httpx.Response(503, text=marker), 'HTTP 503'),
            (httpx.ReadTimeout(marker), '超时'),
            (httpx.ConnectError(marker), '连接失败'),
        ]:
            with self.subTest(expected=expected):
                data,_ = await self.exercise(reply)
                self.assertTrue(data.startswith('ERROR: '))
                self.assertIn(expected, data)

    async def test_text(self):
        data,_ = await self.exercise({'content':[{'type':'text','text':'docs on rate limit and 429'}]})
        self.assertEqual(data, 'docs on rate limit and 429')
        data,_ = await self.exercise({'content':[{'type':'text','text':'x'*18000}]})
        self.assertEqual(data, 'x'*16000+'\n[已截断]')

    def test_boundaries(self):
        for q in ['C:/private/sample', 'path:/tmp/sample', '[/home/sample]', 'https://example.invalid',
                  'a@b.invalid', 'password=test', 'Bearer token', '../file', '']:
            with self.subTest(query=q), self.assertRaises(ValueError):
                api['prepare']({'tool':name, 'query':q})
        self.assertEqual(api['prepare']({'tool':'query-docs','query':'public','library':' /python/cpython '})[1]['libraryId'], '/python/cpython')


if __name__ == '__main__':
    unittest.main(verbosity=2)

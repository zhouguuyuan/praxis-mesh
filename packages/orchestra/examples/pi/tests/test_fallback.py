"""Regression tests for the per-request search helper. No network or production state."""
import asyncio
import importlib.util
import tempfile
import unittest
from email.utils import formatdate
from pathlib import Path
from unittest.mock import patch
import httpx
from mcp import McpError
from mcp.types import ErrorData

helper = Path(__file__).resolve().parents[1] / 'public_research.py'
spec = importlib.util.spec_from_file_location('research', helper)
r = importlib.util.module_from_spec(spec)
spec.loader.exec_module(r)


def status(code, retry='22700'):
    request = httpx.Request('POST', 'https://example.org')
    response = httpx.Response(code, headers={'retry-after':retry}, request=request)
    return httpx.HTTPStatusError('private-remote-error', request=request, response=response)


def search(query='Example Library API documentation'):
    return r.search(*r.prepare(dict(tool='web_search_exa', query=query)))


async def lambda_slow(*args):
    await asyncio.sleep(1)


class Search(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        r.COOLDOWN = Path(tmp.name)/'not-created/exa-until'
        self.clock = self.enterContext(patch.object(r.time,'time',return_value=2000000000))

    async def test_cold_start(self):
        self.assertFalse(r.COOLDOWN.parent.exists())
        self.assertEqual(r.remaining(),0)
        with patch.object(r,'run',return_value='429 documentation') as run:
            self.assertEqual(await search(),'429 documentation')
            run.assert_awaited_once()
        self.assertFalse(r.COOLDOWN.exists())

    async def test_nested_rate_limit_docs_and_expiration(self):
        err = ExceptionGroup('sdk',[ExceptionGroup('transport',[status(429)])])
        listing = '- Title: Example Library\n- Context7-compatible library ID: /example/library\n'
        with patch.object(r, 'run', side_effect=[err,listing,'docs',listing,'more docs','Exa back']) as run:
            self.assertIn('Context7',await search())
            self.assertEqual(r.COOLDOWN.read_text(),'2000022700')
            self.assertEqual(run.await_args_list[2].args[1]['libraryId'],'/example/library')
            self.clock.return_value+=100
            self.assertEqual(await search(),'本次来源：Context7 开发文档（非全网搜索）\nmore docs')
            self.assertEqual(r.remaining(),22600)
            self.clock.return_value+=22600
            self.assertEqual(await search(),'Exa back')
            self.assertEqual([c.args[0] for c in run.await_args_list],['web_search_exa','resolve-library-id','query-docs','resolve-library-id','query-docs','web_search_exa'])

    async def test_mcp_limits_and_retry_date(self):
        self.assertEqual(r.rate_delay(status(429,formatdate(2000000022,usegmt=True))),22)
        self.assertEqual(r.rate_delay(status(429,'untrusted')),60)
        self.assertEqual(r.rate_delay(McpError(ErrorData(code=-32000,message='rate limit exceeded'))),60)
        self.assertEqual(r.rate_delay(r.ResearchError(r.service_error('Too many requests'))),60)
        self.assertIsNone(r.rate_delay(ExceptionGroup('mixed',[status(429),status(403)])))

    async def test_transient_fallback_does_not_start_cooldown(self):
        for error in [TimeoutError(), httpx.ReadTimeout('secret'), httpx.ConnectError('secret'),
                      ExceptionGroup('sdk', [httpx.RemoteProtocolError('secret')]), status(503)]:
            with self.subTest(error=type(error).__name__), patch.object(r, 'run', side_effect=error), \
                    patch.object(r, 'web_rss', return_value='Bing RSS fixture') as rss:
                reply = await search('weather')
                self.assertEqual(reply, '本次来源：Bing RSS fixture')
                self.assertNotIn('secret', reply)
                rss.assert_awaited_once_with('weather')
                self.assertFalse(r.COOLDOWN.exists())

    async def test_deadlines_and_failed_backup(self):
        timeout = asyncio.timeout
        with patch.object(r.asyncio, 'timeout', side_effect=lambda seconds: timeout(0)), \
                patch.object(r, 'run', side_effect=lambda_slow), \
                patch.object(r, 'web_rss', side_effect=lambda_slow):
            with self.assertRaisesRegex(r.ResearchError, 'Exa 暂时不可用：请求超时.*备用文档检索失败.*备用网页检索失败'):
                await search()
        self.assertFalse(r.COOLDOWN.exists())

    async def test_no_fallback_on_auth_or_cancel(self):
        for error in [status(401),status(403),asyncio.CancelledError(),
                      ExceptionGroup('mixed', [httpx.ReadTimeout(''), status(403)])]:
            with patch.object(r,'run',side_effect=error),patch.object(r,'web_rss') as rss:
                with self.assertRaises(type(error)):
                    await search('weather')
                rss.assert_not_called()
        self.assertFalse(r.COOLDOWN.exists())

    async def test_context7_remains_separate(self):
        r.remember(22700)
        with patch.object(r,'run',side_effect=status(429)),patch.object(r,'web_rss') as rss:
            with self.assertRaises(httpx.HTTPStatusError):
                await r.search('query-docs',{})
            rss.assert_not_called()
        self.assertEqual(r.remaining(),22700)

    async def rss(self,code,mime,data,query='public query'):
        r.remember(22700)
        def endpoint(req):
            self.assertEqual(req.url.host,'www.bing.com')
            self.assertEqual(req.url.params['q'],query)
            self.assertNotIn('authorization', req.headers)
            return httpx.Response(code,headers={'Content-Type':mime},content=data)
        client=httpx.AsyncClient(transport=httpx.MockTransport(endpoint),trust_env=False)
        with patch.object(httpx,'AsyncClient',return_value=client) as constructor,patch.object(r,'run') as run:
            try:
                return await search(query)
            finally:
                run.assert_not_called()
                constructor.assert_called_once_with(proxy='http://127.0.0.1:7890',trust_env=False,follow_redirects=False,timeout=10)

    async def test_rss(self):
        reply=await self.rss(200,'text/xml; charset=utf-8',b'<rss><channel><item><title>T</title><link>https://example.org</link><description>OK</description></item></channel></rss>')
        self.assertIn('https://example.org',reply)
        self.assertIn('Bing RSS',reply)

    async def test_rss_site_filter_before_result_limit(self):
        query = 'Example API site:Example.org'
        def feed(hosts):
            items = ''.join(f'<item><title>T</title><link>https://{host}/</link></item>' for host in hosts)
            return f'<rss><channel>{items}</channel></rss>'.encode()
        wrong = ['example.org.invalid','notexample.org','example.org:pw@other.invalid',
                 'other.invalid@example.org','[invalid','other.invalid']
        reply = await self.rss(200,'text/xml',feed(wrong + ['example.org','docs.example.org']),query)
        self.assertTrue(reply.startswith('本次来源：Bing RSS'))
        self.assertEqual(reply.count('https://'),2)
        self.assertIn('https://example.org/',reply)
        self.assertIn('https://docs.example.org/',reply)
        with self.assertRaisesRegex(r.ResearchError,'Exa 匿名限流.*22700.*指定站点没有可用结果'):
            await self.rss(200,'text/xml',feed(wrong),query)

    async def test_challenge_not_search_success(self):
        for code in (202,200):
            with self.assertRaisesRegex(r.ResearchError,'验证页') as caught:
                await self.rss(code,'text/html',b'<form id="challenge-form">untrusted</form>')
            self.assertNotIn('untrusted',str(caught.exception))

    async def test_invalid_feed(self):
        for data in (b'<rss/>', b'<!DOCTYPE rss><rss/>', b'broken', b'X'*524289):
            with self.assertRaises(r.ResearchError):
                await self.rss(200,'application/rss+xml',data)

if __name__=='__main__':
    unittest.main(verbosity=2)

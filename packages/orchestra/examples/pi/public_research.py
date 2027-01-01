"""Pi 的匿名公开资料查询。只接受固定工具；不读取 Claude 或其他客户端的认证配置。"""
import asyncio
import json
import math
import re
import sys
import time
from email.utils import parsedate_to_datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit
from xml.etree import ElementTree

import httpx
from mcp import ClientSession, McpError
from mcp.client.streamable_http import streamable_http_client
from mcp.types import PaginatedRequestParams

PROXY = 'http://127.0.0.1:7890'
COOLDOWN = Path.home() / '.cache/pi-public-research/exa-until'
ENDPOINTS = {'web_search_exa': 'https://mcp.exa.ai/mcp',
             'resolve-library-id': 'https://mcp.context7.com/mcp',
             'query-docs': 'https://mcp.context7.com/mcp'}


PRIVATE = re.compile(r'(?i)(?:[\x00-\x1f\\]|://|@|(?:^|\s)(?:~|\.{1,2})/|(?:^|\s)/(?:home|users|root|tmp|etc|var|opt|run|srv|mnt|proc|dev|private|data)/|(?:api[_-]?key|token|password|authorization)\s*[:=]|Bearer\s|\b(?:sk-|ghp_|github_pat_)\S+|\b[a-z0-9_-]{40,}\b)')


def prepare(request):
    name = request['tool']
    if name not in ENDPOINTS:
        raise ValueError('不支持此工具')
    query = request['query'].strip()
    if not 1 <= len(query) <= 400 or PRIVATE.search(query) or re.search(r'(?:^|[\s(\'"=:\[])(?:[a-zA-Z]:)?/',query):
        raise ValueError('仅允许简短公开检索词，禁止路径、网址、认证信息或个人数据')
    args={'query':query}
    if name=='web_search_exa':
        args['numResults']=5
    else:
        library=request['library'].strip()
        pattern = r'/[a-zA-Z0-9._+-]+/[a-zA-Z0-9._+-]+(?:/[a-zA-Z0-9._+-]+)?' if name=='query-docs' else r'[a-zA-Z0-9._+ -]+'
        if not 1<=len(library)<=100 or not re.fullmatch(pattern,library) or PRIVATE.search(library) or any(s in ('.','..') for s in library.split('/')):
            raise ValueError('只接受公开的库名或 /组织/库 形式的 Context7 ID')
        args['libraryId' if name=='query-docs' else 'libraryName']=library
    return name,args


class ResearchError(Exception):
    """仅传入本地固定诊断，不回显远端文本、URL 或查询。"""


RATE_MESSAGE = '匿名服务限流或配额用尽，请稍后再查'
LIMIT = re.compile(r'(?i)\b(?:429|too many requests|rate[ -]?limit(?:ed|ing)?|quota exceeded)\b')


def service_error(message):
    if LIMIT.search(message):
        return RATE_MESSAGE
    if re.search(r'(?i)\b(?:401|403|unauthorized|forbidden)\b', message):
        return '服务拒绝匿名访问'
    return '上游工具执行失败'


async def discover(session, name):
    cursor = None
    seen = set()
    for _ in range(10):
        page = await session.list_tools(params=PaginatedRequestParams(cursor=cursor))
        for tool in page.tools:
            if tool.name == name:
                return tool
        cursor = page.nextCursor
        if not cursor:
            raise ResearchError('服务未提供请求工具，请检查工具名或服务版本')
        if cursor in seen:
            raise ResearchError('工具列表分页游标重复')
        seen.add(cursor)
    raise ResearchError('工具列表超过 10 页，未找到请求工具')


def result_text(result):
    text = '\n'.join(b.text for b in result.content if b.type == 'text').strip()
    if result.isError:
        raise ResearchError(service_error(text))
    if not text and result.structuredContent:
        text = json.dumps(result.structuredContent, ensure_ascii=False)
    if not text:
        raise ResearchError('工具未返回文本或结构化内容')
    return text[:16000] + ('\n[已截断]' if len(text) > 16000 else '')


async def run(name, args):
    async with httpx.AsyncClient(proxy=PROXY,trust_env=False,follow_redirects=False,timeout=25) as http:
        async with streamable_http_client(ENDPOINTS[name],http_client=http) as (read,write,_):
            async with ClientSession(read,write) as session:
                await session.initialize()
                tool = await discover(session, name)
                if name=='web_search_exa' and 'objective' in tool.inputSchema.get('required',[]):
                    args['objective']='Find primary public sources and relevant excerpts for this query.'
                return result_text(await session.call_tool(name, args))


def fault(error):
    if isinstance(error, BaseExceptionGroup):
        return '；'.join(dict.fromkeys(fault(e) for e in error.exceptions))[:300]
    if isinstance(error, ResearchError):
        return str(error)
    if isinstance(error, httpx.HTTPStatusError):
        status = error.response.status_code
        if status == 429:
            wait = error.response.headers.get('Retry-After', '')
            delay = f'{wait} 秒后再查' if re.fullmatch(r'[0-9]{1,7}', wait) else '请稍后再查'
            return f'HTTP 429，匿名服务限流，{delay}'
        return f'HTTP {status}'
    if isinstance(error, McpError):
        return f'JSON-RPC {error.error.code}，{service_error(error.error.message)}'
    if isinstance(error, (httpx.TimeoutException, TimeoutError)):
        return '请求超时，请检查本地代理或服务响应'
    if isinstance(error, (httpx.ProxyError, httpx.ConnectError)):
        return '连接失败，请检查本地代理和上游连通性'
    return '客户端异常：' + type(error).__name__


def rate_delay(exc):
    """Only explicit rate limits. Ordinary search results may themselves discuss HTTP 429."""
    if isinstance(exc, ExceptionGroup):
        delays = [rate_delay(child) for child in exc.exceptions]
        return max(delays) if all(delay is not None for delay in delays) else None
    if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 429:
        value = exc.response.headers.get('Retry-After', '').strip()
        if re.fullmatch('[0-9]{1,7}', value):
            return int(value)
        try:
            return max(0, math.ceil(parsedate_to_datetime(value).timestamp() - time.time()))
        except (ValueError, TypeError, OverflowError, OSError):
            return 60
    if isinstance(exc, McpError) and (exc.error.code == 429 or LIMIT.search(exc.error.message)):
        return 60
    if isinstance(exc, ResearchError) and str(exc) == RATE_MESSAGE:
        return 60
    return None


def remaining():
    try:
        return max(0, math.ceil(int(COOLDOWN.read_text()) - time.time()))
    except (OSError, ValueError, OverflowError):
        return 0


def remember(delay):
    # Each Pi invocation starts a fresh process. Persist only an expiry, never a query.
    try:
        COOLDOWN.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=COOLDOWN.parent, delete_on_close=False, mode='w') as f:
            f.write(str(math.ceil(time.time() + delay)))
            f.close()
            if delay > remaining():
                Path(f.name).replace(COOLDOWN)
    except OSError:
        pass  # A read-only cache must not prevent this search.


async def documentation(query):
    # Only resolve an explicit library prefix. Do not treat arbitrary prose as a library ID.
    match = re.match(r'([\w.+-]+(?: +[\w.+-]+){0,4}?) +(?:api|docs?|documentation|sdk|文档|官方文档)\b', query, re.I)
    if not match:
        return None
    library = match[1]
    listing = await run(*prepare(dict(tool='resolve-library-id', library=library, query=query)))
    candidate = re.search(r'^- Title: ' + re.escape(library) + r'\s*\n- Context7-compatible library ID: (\S+)',
                          listing, re.I | re.M)
    if not candidate:
        return None
    doc = await run(*prepare(dict(tool='query-docs', library=candidate[1], query=query)))
    return 'Context7 开发文档（非全网搜索）\n' + doc


SITE = re.compile(r'(?:^|\s)site:([a-z0-9-]+(?:\.[a-z0-9-]+)+)(?=\s|$)', re.I | re.ASCII)


async def web_rss(query):
    async with httpx.AsyncClient(proxy=PROXY, trust_env=False, follow_redirects=False, timeout=10) as http:
        async with http.stream('GET', 'https://www.bing.com/search', params={'q': query, 'format': 'rss'}) as response:
            response.raise_for_status()
            mime = response.headers.get('content-type', '').partition(';')[0].strip().lower()
            if response.status_code != 200 or mime not in ('text/xml', 'application/xml', 'application/rss+xml'):
                raise ResearchError('未收到搜索结果（可能是验证页或非 RSS 响应）')
            raw = bytearray()
            async for chunk in response.aiter_bytes(16384):
                raw.extend(chunk)
                if len(raw) > 524288:
                    raise ResearchError('搜索响应过大')
    if b'<!DOCTYPE' in raw or b'\x00' in raw:
        raise ResearchError('搜索响应不是普通 RSS')
    try:
        feed = ElementTree.fromstring(raw.decode('utf-8'))
    except (UnicodeError, ElementTree.ParseError):
        raise ResearchError('搜索结果不是有效 RSS') from None
    # Bing RSS can ignore site: and return other domains even among the first five.
    sites = SITE.findall(query.lower())
    results = []
    for item in feed.findall('./channel/item'):
        link = (item.findtext('link') or '').strip()
        if sites:
            try:
                url = urlsplit(link)
            except ValueError:
                continue
            host = url.hostname or ''
            if url.username is not None or not any(host == site or host.endswith('.' + site) for site in sites):
                continue
        title = (item.findtext('title') or '').strip()
        if title and re.fullmatch(r'https?://[^\s<>]+', link):
            results.append(f'{title[:300]}\n{link[:1500]}\n{(item.findtext("description") or "")[:1000]}')
            if len(results) == 5:
                break
    if not results:
        raise ResearchError('指定站点没有可用结果' if sites else '没有可用的网页结果')
    return 'Bing RSS 网页摘要\n' + '\n\n'.join(results)


def transient(exc):
    # MCP wraps transport failures in task groups. Never downgrade an auth
    # refusal, protocol bug or cancellation mixed in with a timeout.
    if isinstance(exc, ExceptionGroup):
        return all(transient(child) for child in exc.exceptions)
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in (408, 502, 503, 504)
    return isinstance(exc, (TimeoutError, httpx.TimeoutException, httpx.NetworkError,
                            httpx.RemoteProtocolError))


async def search(name, args):
    if name != 'web_search_exa':
        return await run(name, args)
    wait = remaining()
    if not wait:
        try:
            # Leave room within the 35 s process budget for both fallbacks.
            async with asyncio.timeout(16):
                return await run(name, args)
        except Exception as exc:
            wait = rate_delay(exc)
            if wait is not None:
                remember(wait)
            elif transient(exc):
                notice = 'Exa 暂时不可用：' + fault(exc) + '；'
            else:
                raise
    if wait is not None:
        notice = f'Exa 匿名限流（约 {wait} 秒后恢复尝试）；'
    query = args['query']
    try:
        async with asyncio.timeout(7):
            text = None if SITE.search(query) else await documentation(query)
    except (ValueError, TimeoutError, httpx.HTTPError, ResearchError, McpError, ExceptionGroup) as exc:
        notice += '备用文档检索失败：' + fault(exc) + '；'
        text = None
    if not text:
        try:
            async with asyncio.timeout(10):
                text = await web_rss(query)
        except Exception as exc:
            raise ResearchError(notice + '备用网页检索失败：' + fault(exc)) from None
    return '本次来源：' + text


if __name__=='__main__':
    try:
        item=prepare(json.loads(sys.stdin.read(4096)))
    except (KeyError, AttributeError, TypeError, ValueError):
        sys.exit('需要简短的公开检索词或合法库名，禁止私有数据。')
    try:
        print(asyncio.run(asyncio.wait_for(search(*item),timeout=35)))
    except Exception as exc:
        service = 'Exa' if item[0] == 'web_search_exa' else 'Context7'
        sys.exit(f'匿名 MCP {service} 不可用（{fault(exc)}）；未使用密钥。')

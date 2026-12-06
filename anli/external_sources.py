"""已授权 API / Streamable HTTP MCP 接入。密钥仅从环境读取。"""
import json
import os
from pathlib import Path
import urllib.request
import urllib.error
import socket
from urllib.parse import urlparse
from .collection import read_json
from .redact import redact
from . import __version__


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError('不跨地址转发认证头')


class ExternalSources:
    def __init__(self, root, opener=None):
        self.providers = read_json(Path(root)/'external_sources.json', [])
        if not isinstance(self.providers, list):
            self.providers = []
        self.opener = opener or urllib.request.build_opener(NoRedirect()).open

    def status(self):
        return [{'name': str(p.get('name', '外部数据源'))[:80], 'kind': p.get('kind'),
                 'enabled': p.get('enabled') is True, 'credential_ready': bool(os.environ.get(str(p.get('token_env', '')))),
                 'notice': '配置存在不代表账号权益或接口连通已验证'} for p in self.providers[:4] if isinstance(p, dict)]

    def _post(self, provider, payload, session=None):
        url = urlparse(provider.get('endpoint', ''))
        if url.scheme != 'https' or not url.hostname or url.username or url.password or url.query or url.fragment:
            raise ValueError('需使用无凭据、无查询参数的 HTTPS 端点')
        token = os.environ.get(provider.get('token_env', ''), '')
        if not token:
            raise ValueError('未配置授权令牌')
        headers = {'Content-Type':'application/json', 'Accept':'application/json, text/event-stream', 'Authorization':'Bearer '+token, 'MCP-Protocol-Version':'2025-11-25'}
        if session:
            headers.update({'Mcp-Session-Id':session, 'MCP-Protocol-Version':'2025-11-25'})
        req = urllib.request.Request(provider['endpoint'], json.dumps(payload, ensure_ascii=False).encode('utf-8'), headers, method='POST')
        with self.opener(req, timeout=15) as response:
            raw = response.read(1048577)
            if len(raw)>1048576:
                raise ValueError('数据源返回超过1MB预算')
            session = response.headers.get('Mcp-Session-Id', session)
            if not raw.strip():
                return {}, session
            if response.headers.get('Content-Type', '').startswith('text/event-stream'):
                for line in raw.decode('utf-8').splitlines():
                    if line.startswith('data:'):
                        try:
                            value = json.loads(line[5:].strip())
                        except ValueError:
                            continue
                        if value.get('id') == payload.get('id') and ('result' in value or 'error' in value):
                            return value, session
                raise ValueError('MCP流中未取得对应请求结果')
            return json.loads(raw), session

    def search(self, query):
        results = []
        for provider in self.providers[:4]:
            if not isinstance(provider, dict) or provider.get('enabled') is not True:
                continue
            name = str(provider.get('name', '外部数据源'))[:80]
            if not os.environ.get(str(provider.get('token_env', ''))):
                results.append({'provider':name,'status':'unavailable','reason':'credentials_missing','verified':False,
                                'notice':'未配置该来源授权令牌，未发出请求；本地分析继续。'})
                continue
            try:
                if provider.get('kind') == 'mcp':
                    init, session = self._post(provider, {'jsonrpc':'2.0', 'id':1, 'method':'initialize', 'params':{'protocolVersion':'2025-11-25', 'capabilities':{}, 'clientInfo':{'name':'anli', 'version':__version__}}})
                    if 'error' in init or (init.get('result') or {}).get('protocolVersion') != '2025-11-25':
                        raise ValueError('MCP初始化失败')
                    self._post(provider, {'jsonrpc':'2.0', 'method':'notifications/initialized'}, session)
                    listing, session = self._post(provider, {'jsonrpc':'2.0', 'id':2, 'method':'tools/list'}, session)
                    tool = provider.get('search_tool')
                    if tool not in [t['name'] for t in (listing.get('result') or {}).get('tools', [])]:
                        raise ValueError('检索工具不在供应商工具列表中')
                    data, _ = self._post(provider, {'jsonrpc':'2.0', 'id':3, 'method':'tools/call', 'params':{'name':tool, 'arguments':{provider.get('query_argument', 'query'):redact(query)[:500]}}}, session)
                    value = data.get('result', {})
                    if data.get('error') or value.get('isError'):
                        raise ValueError('检索失败')
                    content = '\n'.join(str(c.get('text', '')) for c in value.get('content', []) if c.get('type') == 'text')
                elif provider.get('kind') == 'api':
                    data, _ = self._post(provider, {'query':redact(query)[:500], 'limit':5})
                    if not isinstance(data, dict) or not isinstance(data.get('results'), list):
                        raise ValueError('API需返回results列表')
                    content = json.dumps(data['results'][:5], ensure_ascii=False)
                else:
                    raise ValueError('未知数据源类型')
                empty = provider.get('kind') == 'api' and not data['results']
                results.append({'provider':name, 'status':'no_results' if empty else 'received', 'text':redact(content)[:20000],
                                'verified':False, 'notice':'外部结果待回源核对，未进入金额统计或法条引用'})
            except urllib.error.HTTPError as error:
                reason, notice = {
                    401:('authorization_failed','数据源拒绝授权，核对令牌与账号权益'),
                    403:('authorization_failed','数据源拒绝访问，核对账号权益与接口许可'),
                    429:('quota_or_rate_limit','数据源报告额度或频率限制；已停止本次请求，不自动重试扣费'),
                }.get(error.code, ('provider_http_error',f'数据源HTTP {error.code}，本地分析继续'))
                results.append({'provider':name,'status':'unavailable','reason':reason,'verified':False,'notice':notice})
            except (TimeoutError, socket.timeout):
                results.append({'provider':name,'status':'unavailable','reason':'timeout','verified':False,'notice':'数据源请求超时，不自动重试；本地分析继续。'})
            except urllib.error.URLError:
                results.append({'provider':name,'status':'unavailable','reason':'network_error','verified':False,'notice':'数据源网络连接失败，不自动重试；本地分析继续。'})
            except Exception:
                results.append({'provider':name, 'status':'unavailable', 'reason':'invalid_configuration_or_response', 'verified':False,
                                'notice':'未取得可用结果，请核对接口、授权权益及响应契约；本地分析继续。'})
        return results
